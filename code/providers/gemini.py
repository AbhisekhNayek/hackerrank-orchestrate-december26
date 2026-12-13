"""Gemini Developer API transport, retry policy, and in-run usage accounting."""

import hashlib
import math
import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from threading import Lock

from pydantic import ValidationError

from config import Settings
from providers.base import Generation, MediaPart, Prompt, Reply
from providers.cache import ResponseCache, canonical_json, response_key

TOKEN_FIELDS = {
    "input_tokens": "prompt_token_count",
    "output_tokens": "candidates_token_count",
    "thinking_tokens": "thoughts_token_count",
    "cached_input_tokens": "cached_content_token_count",
    "total_tokens": "total_token_count",
}


class GeminiProvider:
    def __init__(self, settings: Settings, *, use_cache: bool = True, stop_on_quota: bool = False,
                 min_interval: float = 0, sleep: Callable[[float], None] = time.sleep,
                 reserve_call: Callable[[], bool] | None = None):
        self.settings = settings
        self.cache = ResponseCache(settings.cache_path) if use_cache else None
        self.sleep = sleep
        self.client = None
        self.lock = Lock()
        self.calls = 0
        self.cache_hits = 0
        self.calls_with_usage = 0
        self.tokens: Counter[str] = Counter()
        self.token_observations: Counter[str] = Counter()
        self.failures: Counter[str] = Counter()
        self.reserve_call = reserve_call
        self.min_interval = min_interval
        self.last_call: float | None = None
        self.stop_on_quota = stop_on_quota
        self.quota_exhausted = False

    def _client(self):
        from google import genai
        from google.genai import types

        with self.lock:
            if self.client is None:
                self.client = genai.Client(
                    vertexai=False,
                    api_key=self.settings.api_key,
                    http_options=types.HttpOptions(
                        api_version="v1beta",
                        base_url="https://generativelanguage.googleapis.com",
                        timeout=self.settings.timeout_seconds * 1000,
                        retry_options=types.HttpRetryOptions(attempts=1),
                    ),
                )
            return self.client

    def close(self) -> None:
        if self.client is not None:
            self.client.close()
            self.client = None

    def usage_summary(self) -> dict[str, object]:
        with self.lock:
            return {
                "provider": "gemini", "model": self.settings.model, "api_calls": self.calls,
                "cache_hits": self.cache_hits, "calls_with_usage": self.calls_with_usage,
                "calls_without_usage": self.calls - self.calls_with_usage,
                "failed_attempts": dict(self.failures),
                "token_field_observations": dict(self.token_observations),
                **{key: self.tokens.get(key) for key in TOKEN_FIELDS},
            }

    def _record_usage(self, response) -> None:
        metadata = getattr(response, "usage_metadata", None)
        observed = {
            key: count for key, attr in TOKEN_FIELDS.items()
            if isinstance(count := getattr(metadata, attr, None), int)
        }
        if observed:
            with self.lock:
                self.calls_with_usage += 1
                self.tokens.update(observed)
                self.token_observations.update(observed.keys())

    def _claim_call(self) -> bool:
        with self.lock:
            if self.quota_exhausted or self.calls >= self.settings.max_api_calls:
                return False
            if self.min_interval and self.last_call is not None:
                wait = self.min_interval - (time.monotonic() - self.last_call)
                if wait > 0:
                    self.sleep(wait)
            if self.reserve_call is not None and not self.reserve_call():
                return False
            self.last_call = time.monotonic()
            self.calls += 1
            return True

    def _has_call_available(self) -> bool:
        with self.lock:
            return not self.quota_exhausted and self.calls < self.settings.max_api_calls

    def _validated(self, prompt: Prompt[Reply], payload: str | None) -> Reply | None:
        if not payload or not isinstance(payload, str):
            return None
        try:
            parsed = prompt.schema.model_validate_json(payload)
        except ValidationError:
            return None
        key = self.settings.api_key
        if key and (key in payload or key in canonical_json(parsed.model_dump(mode="json"))):
            return None
        return parsed

    def generate(self, prompt: Prompt[Reply], inputs: dict[str, object], *,
                 media: tuple[MediaPart, ...] = ()) -> Generation[Reply]:
        if not self.settings.api_key:
            return Generation("fallback", reason="no_api_key")
        contents = f"{prompt.text}\n\nInput JSON:\n{canonical_json(inputs)}"
        if self.settings.api_key in contents or any(self.settings.api_key in part.label for part in media):
            return Generation("fallback", reason="sensitive_input")
        if sum(len(part.data) for part in media) > 12_000_000:
            return Generation("fallback", reason="inline_media_too_large")

        cache_key = None
        if self.cache is not None:
            fingerprints = [{"sha256": hashlib.sha256(part.data).hexdigest(),
                             "mime": part.mime_type, "label": part.label} for part in media]
            keyed = {"inputs": inputs, "media": fingerprints} if media else inputs
            cache_key = response_key(self.settings.model, prompt, keyed)
            cached = self._validated(prompt, self.cache.get(cache_key))
            if cached is not None:
                with self.lock:
                    self.cache_hits += 1
                return Generation("cache", cached)

        if not self._has_call_available():
            return Generation("fallback", reason="quota_stopped" if self.quota_exhausted else "call_limit")
        try:
            from google.genai import errors, types
            from httpx import TimeoutException, TransportError

            client = self._client()
            if media:
                parts = [types.Part.from_text(text=contents)]
                for part in media:
                    parts.extend((types.Part.from_text(text=part.label),
                                  types.Part.from_bytes(data=part.data, mime_type=part.mime_type)))
                contents = types.Content(role="user", parts=parts)
            config = types.GenerateContentConfig(
                response_mime_type="application/json",
                response_json_schema=prompt.schema.model_json_schema(),
                max_output_tokens=prompt.max_output_tokens,
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            )
        except ImportError:
            return Generation("fallback", reason="sdk_unavailable")
        except (ValueError, OSError):
            return Generation("fallback", reason="client_configuration")

        for attempt in range(self.settings.max_attempts):
            if not self._claim_call():
                return Generation("fallback", reason="call_limit")
            retry_after = 0.0
            try:
                response = client.models.generate_content(model=self.settings.model, contents=contents, config=config)
            except (TimeoutError, TimeoutException):
                reason = "timeout"
            except TransportError:
                reason = "transport_error"
            except ValidationError:
                reason = "invalid_response"
            except errors.APIError as error:
                if error.code == 429:
                    reason = "quota"
                    retry_after = _retry_after(error)
                    if self.stop_on_quota:
                        with self.lock:
                            self.quota_exhausted = True
                elif error.code in {408, 500, 502, 503, 504}:
                    reason = "timeout" if error.code == 408 else "server_error"
                else:
                    reason = f"http_{error.code}" if isinstance(error.code, int) else "api_error"
                    with self.lock:
                        self.failures[reason] += 1
                    return Generation("fallback", reason=reason)
            else:
                self._record_usage(response)
                reply = self._validated(prompt, response.text)
                if reply is not None:
                    if self.cache is not None and cache_key is not None:
                        self.cache.put(cache_key, reply.model_dump_json())
                    return Generation("gemini", reply)
                reason = "invalid_response"

            with self.lock:
                self.failures[reason] += 1
            if attempt + 1 >= self.settings.max_attempts or not self._has_call_available():
                return Generation("fallback", reason=reason)
            if retry_after > self.settings.max_backoff_seconds:
                return Generation("fallback", reason="quota_retry_after")
            backoff = min(self.settings.backoff_seconds * (2 ** attempt), self.settings.max_backoff_seconds)
            self.sleep(max(backoff, retry_after))

        return Generation("fallback", reason="call_limit")


def _retry_after(error) -> float:
    headers = getattr(getattr(error, "response", None), "headers", {})
    raw = headers.get("Retry-After") if headers else None
    if not raw:
        return 0.0
    try:
        seconds = float(raw)
        return max(seconds, 0.0) if math.isfinite(seconds) else 0.0
    except ValueError:
        try:
            when = parsedate_to_datetime(raw)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return max((when - datetime.now(timezone.utc)).total_seconds(), 0.0)
        except (TypeError, ValueError, OverflowError):
            return 0.0
