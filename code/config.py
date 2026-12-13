"""Environment configuration shared by the CLI and Gemini provider."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = "gemini-3.5-flash-lite"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    api_key: str | None = field(default=None, repr=False)
    model: str = DEFAULT_MODEL
    mode: str = "offline"
    timeout_seconds: int = 20
    max_attempts: int = 3
    max_api_calls: int = 100
    backoff_seconds: int = 1
    max_backoff_seconds: int = 16
    cache_path: Path = REPO_ROOT / ".campaigniq-cache" / "responses.sqlite"

    @classmethod
    def from_environment(cls, env_file: Path = REPO_ROOT / ".env") -> "Settings":
        local = dotenv_values(env_file, interpolate=False) if env_file.is_file() else {}

        def value(name: str, default: str = "") -> str:
            return (os.environ.get(name, local.get(name, default)) or "").strip()

        def integer(name: str, default: int, low: int, high: int) -> int:
            try:
                number = int(value(name, str(default)))
            except ValueError:
                raise ConfigError(f"{name} must be an integer from {low} to {high}") from None
            if not low <= number <= high:
                raise ConfigError(f"{name} must be an integer from {low} to {high}")
            return number

        mode = value("CAMPAIGNIQ_MODE", "offline")
        if mode not in {"offline", "gemini"}:
            raise ConfigError("CAMPAIGNIQ_MODE must be offline or gemini")
        model = value("GEMINI_MODEL", DEFAULT_MODEL)
        if not re.fullmatch(r"(?:models/)?[A-Za-z0-9._-]+", model):
            raise ConfigError("GEMINI_MODEL must be a valid Gemini model identifier")
        key = (os.environ.get("GEMINI_API_KEY", "").strip()
               or os.environ.get("GOOGLE_API_KEY", "").strip()
               or str(local.get("GEMINI_API_KEY") or local.get("GOOGLE_API_KEY") or "").strip())
        cache_path = Path(value("CAMPAIGNIQ_CACHE_PATH", ".campaigniq-cache/responses.sqlite"))
        if str(cache_path) == ".":
            raise ConfigError("CAMPAIGNIQ_CACHE_PATH must name a SQLite file")
        return cls(
            api_key=key or None,
            model=model,
            mode=mode,
            timeout_seconds=integer("CAMPAIGNIQ_TIMEOUT_SECONDS", 20, 1, 120),
            max_attempts=integer("CAMPAIGNIQ_MAX_ATTEMPTS", 3, 1, 8),
            max_api_calls=integer("CAMPAIGNIQ_MAX_API_CALLS", 100, 0, 10000),
            backoff_seconds=integer("CAMPAIGNIQ_BACKOFF_SECONDS", 1, 1, 60),
            max_backoff_seconds=integer("CAMPAIGNIQ_MAX_BACKOFF_SECONDS", 16, 1, 120),
            cache_path=REPO_ROOT / cache_path,
        )
