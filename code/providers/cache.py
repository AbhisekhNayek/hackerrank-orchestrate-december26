import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from providers.base import Prompt


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def response_key(model: str, prompt: Prompt, inputs: dict[str, object]) -> str:
    document = {
        "model": model,
        "prompt_version": prompt.version,
        "prompt": prompt.text,
        "schema_version": prompt.schema_version,
        "schema": prompt.schema.model_json_schema(),
        "inputs": inputs,
        "generation_profile": "gemini-developer-json-v1",
    }
    if prompt.max_output_tokens != 256:
        document["max_output_tokens"] = prompt.max_output_tokens
    return hashlib.sha256(canonical_json(document).encode("utf-8")).hexdigest()


class ResponseCache:
    """An optional local cache of successful, validated responses."""

    def __init__(self, path: Path):
        self.path = path

    def get(self, key: str) -> str | None:
        try:
            if not self.path.is_file():
                return None
            uri = self.path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
                row = db.execute("SELECT payload FROM responses WHERE key = ?", (key,)).fetchone()
                return row[0] if row is not None else None
        except (sqlite3.Error, OSError):
            return None

    def put(self, key: str, payload: str) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS responses (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
                db.execute("INSERT OR REPLACE INTO responses VALUES (?, ?)", (key, payload))
        except (sqlite3.Error, OSError):
            # The cache is advisory. An unavailable cache must not discard a valid reply.
            return
