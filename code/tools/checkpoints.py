"""Durable per-case checkpoints tied to exact run inputs and planner code."""

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from engine.plan_validation import validate_plan
from providers.cache import canonical_json
from schemas import CampaignPlan, CampaignRequest


def document_hash(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _file_hash(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _file_set_hash(root: Path, paths) -> str:
    return document_hash([(path.relative_to(root).as_posix(), _file_hash(path))
                          for path in sorted(set(paths)) if path.is_file()])


def planner_version(code: Path) -> str:
    packages = ("engine", "evaluation", "prompts", "providers", "tools")
    files = [*code.glob("*.py"), code / "requirements.txt"]
    for package in packages:
        files.extend((code / package).rglob("*.py"))
    return _file_set_hash(code, files)


def evidence_version(dataset: Path) -> str:
    return _file_set_hash(dataset, [*dataset.glob("*.sqlite"), *dataset.glob("*.sqlite-wal"),
                                    *(dataset / "campaign_briefs").rglob("*"), *(dataset / "media").rglob("*")])


def response_version(path: Path) -> str:
    return _file_set_hash(path.parent, (path, path.with_name(path.name + "-wal")))


@dataclass
class CompletedCase:
    plan: CampaignPlan
    trace: dict
    resumed: bool = False


class Checkpoints:
    def __init__(self, path: Path, run_key: str):
        self.path = path
        self.run_key = run_key

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=30)
        try:
            with self.db:
                self.db.execute("CREATE TABLE IF NOT EXISTS completed ("
                                "run_key TEXT, case_id TEXT, payload TEXT NOT NULL, digest TEXT NOT NULL, "
                                "PRIMARY KEY (run_key, case_id))")
                self.db.execute("CREATE TABLE IF NOT EXISTS model_dispatches ("
                                "run_key TEXT PRIMARY KEY, count INTEGER NOT NULL CHECK (count >= 0))")
        except BaseException:
            self.db.close()
            raise
        return self

    def __exit__(self, *exc):
        self.db.close()

    def lookup(self, request: CampaignRequest) -> CompletedCase | None:
        row = self.db.execute("SELECT payload, digest FROM completed WHERE run_key=? AND case_id=?",
                              (self.run_key, request.case_id)).fetchone()
        if row is None:
            return None
        raw, digest = row
        if hashlib.sha256(raw.encode("utf-8")).hexdigest() != digest:
            return None
        try:
            entry = json.loads(raw)
            plan = CampaignPlan.model_validate_json(canonical_json(entry["plan"]))
            trace = entry["trace"]
            if (trace["case_id"] != request.case_id or trace["as_of"] != request.as_of.isoformat()
                    or trace["run_key"] != self.run_key or trace["final_plan"] != entry["plan"]):
                return None
            validate_plan(plan, request, set(trace["validation"]["verified_source_ids"]))
            if not all(key in trace for key in ("model_usage", "model_budget_used", "creative_cache_hits")):
                return None
        except (KeyError, TypeError, ValueError):
            return None
        return CompletedCase(plan, trace, resumed=True)

    def save(self, case: CompletedCase) -> None:
        raw = canonical_json({"plan": case.plan.model_dump(mode="json", exclude_unset=True), "trace": case.trace})
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO completed VALUES (?, ?, ?, ?)",
                            (self.run_key, case.plan.case_id, raw, digest))

    def reserve_dispatch(self, limit: int) -> bool:
        """Persist a call reservation before dispatch, including across restarts."""
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO model_dispatches VALUES (?, 0)", (self.run_key,))
            changed = self.db.execute("UPDATE model_dispatches SET count=count+1 WHERE run_key=? AND count<?",
                                      (self.run_key, limit))
            return changed.rowcount == 1

    def dispatches(self) -> int:
        row = self.db.execute("SELECT count FROM model_dispatches WHERE run_key=?", (self.run_key,)).fetchone()
        return row[0] if row else 0
