import base64
import io
import json
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from google import genai

from config import REPO_ROOT, Settings
from main import smoke_gemini, smoke_media
from prompts import CONNECTIVITY
from providers.cache import ResponseCache, response_key
from providers.gemini import GeminiProvider

FAKE_KEY = "offline-unit-test-placeholder"


def response(status: int = 200, *, text: str = '{"status":"ok"}', retry_after: str | None = None) -> httpx.Response:
    if status != 200:
        headers = {"Retry-After": retry_after} if retry_after is not None else {}
        return httpx.Response(status, headers=headers, json={"error": {"code": status, "message": FAKE_KEY}})
    return httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": text}], "role": "model"}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 3, "thoughtsTokenCount": 1,
                          "cachedContentTokenCount": 0, "totalTokenCount": 9},
    })


class ProviderTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = Settings(api_key=FAKE_KEY, cache_path=Path(directory.name) / "responses.sqlite")
        self.requests = []
        self.sleeps = []

    def use_transport(self, *events):
        planned = iter(events)
        real_client = genai.Client

        def handle(request):
            self.requests.append(request)
            event = next(planned)
            if isinstance(event, Exception):
                raise event
            return event

        def make_client(**kwargs):
            options = kwargs["http_options"]
            options.httpx_client = httpx.Client(transport=httpx.MockTransport(handle))
            return real_client(**kwargs)

        intercept = patch("google.genai.Client", side_effect=make_client)
        intercept.start()
        self.addCleanup(intercept.stop)

    def provider(self, **overrides):
        provider = GeminiProvider(replace(self.settings, **overrides), sleep=self.sleeps.append)
        self.addCleanup(provider.close)
        return provider

    def test_sdk_request_schema_timeout_and_usage(self):
        self.use_transport(response())
        provider = self.provider(timeout_seconds=7)
        result = provider.generate(CONNECTIVITY, {})
        self.assertEqual(result.origin, "gemini")
        self.assertEqual(self.requests[0].url.host, "generativelanguage.googleapis.com")
        self.assertIn("gemini-3.5-flash-lite", self.requests[0].url.path)
        self.assertEqual(self.requests[0].extensions["timeout"]["read"], 7)
        body = json.loads(self.requests[0].content)
        self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
        self.assertIn("responseJsonSchema", body["generationConfig"])
        self.assertNotIn(FAKE_KEY, self.requests[0].content.decode())
        summary = provider.usage_summary()
        self.assertEqual(summary["cached_input_tokens"], 0)
        self.assertEqual(summary["thinking_tokens"], 1)
        self.assertEqual(summary["total_tokens"], 9)

    def test_retry_after_429_timeout_and_exponential_backoff(self):
        self.use_transport(response(429, retry_after="1.5"), httpx.ReadTimeout("timeout"), response())
        provider = self.provider()
        result = provider.generate(CONNECTIVITY, {})
        self.assertEqual(result.origin, "gemini")
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.sleeps, [1.5, 2])
        self.assertEqual(provider.usage_summary()["calls_without_usage"], 2)

    def test_excessive_quota_delay_falls_back(self):
        self.use_transport(response(429, retry_after="90"))
        result = self.provider().generate(CONNECTIVITY, {})
        self.assertEqual(result.reason, "quota_retry_after")
        self.assertEqual(self.sleeps, [])

    def test_invalid_json_counts_usage_and_is_not_cached(self):
        self.use_transport(response(text='{"status":false}'), response())
        provider = self.provider()
        self.assertEqual(provider.generate(CONNECTIVITY, {}).origin, "gemini")
        self.assertEqual(provider.usage_summary()["total_tokens"], 18)
        self.assertEqual(provider.usage_summary()["api_calls"], 2)
        self.assertEqual(self.sleeps, [1])

    def test_persistent_cache_is_validated_and_spends_no_calls(self):
        self.use_transport(response(), response())
        self.assertEqual(self.provider().generate(CONNECTIVITY, {}).origin, "gemini")
        offline_budget = self.provider(max_api_calls=0)
        self.assertEqual(offline_budget.generate(CONNECTIVITY, {}).origin, "cache")
        self.assertEqual(offline_budget.usage_summary()["api_calls"], 0)
        self.assertIsNone(offline_budget.usage_summary()["total_tokens"])
        key = response_key(self.settings.model, CONNECTIVITY, {})
        ResponseCache(self.settings.cache_path).put(key, '{"status":false}')
        self.assertEqual(self.provider().generate(CONNECTIVITY, {}).origin, "gemini")

    def test_cache_key_includes_all_versions_model_and_input(self):
        key = response_key(self.settings.model, CONNECTIVITY, {"x": 1})
        for model, prompt, inputs in (
            ("gemini-example", CONNECTIVITY, {"x": 1}),
            (self.settings.model, replace(CONNECTIVITY, version="changed"), {"x": 1}),
            (self.settings.model, replace(CONNECTIVITY, schema_version="changed"), {"x": 1}),
            (self.settings.model, CONNECTIVITY, {"x": 2}),
        ):
            self.assertNotEqual(key, response_key(model, prompt, inputs))

    def test_call_budget_and_permanent_error(self):
        self.use_transport(response(403))
        provider = self.provider(max_api_calls=1)
        self.assertEqual(provider.generate(CONNECTIVITY, {}).reason, "http_403")
        self.assertEqual(provider.generate(CONNECTIVITY, {}).reason, "call_limit")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.sleeps, [])

    def test_no_key_uses_no_network_or_cache(self):
        provider = self.provider(api_key=None)
        self.assertEqual(provider.generate(CONNECTIVITY, {}).reason, "no_api_key")
        self.assertFalse(self.settings.cache_path.exists())
        self.assertEqual(provider.usage_summary()["api_calls"], 0)

    def test_configured_key_is_never_sent_as_prompt_content(self):
        provider = self.provider()
        self.assertEqual(provider.generate(CONNECTIVITY, {"text": FAKE_KEY}).reason, "sensitive_input")
        self.assertEqual(provider.usage_summary()["api_calls"], 0)

    def test_smoke_bypasses_cache_and_does_not_retry(self):
        self.use_transport(response(429, retry_after="1"))
        key = response_key(self.settings.model, CONNECTIVITY, {})
        ResponseCache(self.settings.cache_path).put(key, '{"status":"ok"}')
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(smoke_gemini(self.settings), 1)
        result = json.loads(output.getvalue())
        self.assertEqual(result["api_calls"], 1)
        self.assertEqual(result["status"], "quota")
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn(FAKE_KEY, output.getvalue())

    def test_media_smoke_sends_release_image_and_records_actual_usage(self):
        self.use_transport(response(text='{"visible_objects":["fixture object"]}'))
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(smoke_media(self.settings), 0)
        stats = json.loads(output.getvalue())
        body = json.loads(self.requests[0].content)
        inline, = [part["inlineData"] for part in body["contents"][0]["parts"] if "inlineData" in part]
        self.assertEqual(base64.urlsafe_b64decode(inline["data"]), (REPO_ROOT / "dataset" / stats["asset"]).read_bytes())
        self.assertEqual((stats["api_calls"], stats["input_tokens"], stats["output_tokens"]), (1, 5, 3))

    def test_creative_provider_stops_after_first_quota_error_and_counts_it(self):
        self.use_transport(response(429), response())
        provider = GeminiProvider(self.settings, stop_on_quota=True, sleep=self.sleeps.append)
        self.addCleanup(provider.close)
        self.assertEqual(provider.generate(CONNECTIVITY, {}).reason, "quota")
        self.assertEqual(provider.generate(CONNECTIVITY, {}).reason, "quota_stopped")
        self.assertEqual(provider.usage_summary()["failed_attempts"], {"quota": 1})
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.sleeps, [])
