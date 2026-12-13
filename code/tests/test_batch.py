"""Exercise the real planning entry point through interruptions and stale inputs."""

import csv
import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent import plan_case
from engine.plan_validation import PlanError, validate_plan
from main import main
from schemas import EvidenceRef
from tools.checkpoints import Checkpoints, evidence_version
from tools.csv_io import JSON_COLUMNS, read_plans
from tools.evidence import EvidenceStore

DATASET = Path(__file__).resolve().parents[2] / "dataset"


class BatchTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        with (DATASET / "sample_marketing_requests.csv").open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            self.header = reader.fieldnames
            self.rows = [next(reader), next(reader)]
        self.requests_path = self.root / "requests.csv"
        self.output = self.root / "output.csv"
        self.trace = self.root / "trace.jsonl"
        self.checkpoint = self.root / "checkpoint.sqlite"
        self.write_requests()
        self.args = ["--offline", "--requests", str(self.requests_path), "--output", str(self.output),
                     "--trace", str(self.trace), "--checkpoint", str(self.checkpoint)]

    def write_requests(self):
        with self.requests_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=self.header)
            writer.writeheader()
            writer.writerows(self.rows)

    def run_cli(self, args=None):
        with redirect_stderr(io.StringIO()):
            return main(self.args if args is None else args)

    def records(self):
        return [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]

    def test_interrupt_commits_only_validated_cases_and_resumes(self):
        self.output.write_bytes(b"existing file")
        paused = iter((False, True))

        def interrupt(request, *args, **kwargs):
            if next(paused):
                raise KeyboardInterrupt
            return plan_case(request, *args, **kwargs)

        with patch("main.plan_case", side_effect=interrupt):
            self.assertEqual(self.run_cli(), 130)
        self.assertEqual(self.output.read_bytes(), b"existing file")
        self.assertFalse(self.trace.exists())

        with patch("main.plan_case", wraps=plan_case) as planner:
            self.assertEqual(self.run_cli(), 0)
            self.assertEqual(planner.call_count, 1)
        first, second, summary = self.records()
        self.assertTrue(first["resumed"])
        self.assertFalse(second["resumed"])
        self.assertEqual(summary["usage"]["resumed_cases"], 1)
        generated = list(read_plans(self.output))
        self.assertEqual([p.case_id for p in generated], [r["case_id"] for r in self.rows])
        for plan, trace in zip(generated, (first, second), strict=True):
            self.assertEqual(trace["final_plan"], plan.model_dump(mode="json", exclude_unset=True))
            self.assertEqual(trace["validation"]["status"], "passed")
            self.assertEqual(trace["model_usage"]["api_calls"], 0)
        self.assertNotIn(b"\r\n", self.output.read_bytes())
        with self.output.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                for column in JSON_COLUMNS:
                    objects = json.loads(row[column])
                    self.assertIsInstance(objects, list)
                    self.assertTrue(all(isinstance(item, dict) for item in objects))
                    self.assertEqual(row[column], json.dumps(objects, ensure_ascii=False, separators=(",", ":")))

    def test_request_and_code_changes_force_replanning(self):
        self.assertEqual(self.run_cli(), 0)
        self.rows[0]["question"] += " Recheck the current delivery."
        self.write_requests()
        with patch("main.plan_case", wraps=plan_case) as planner:
            self.assertEqual(self.run_cli(), 0)
            self.assertEqual(planner.call_count, 2)
        with patch("main.planner_version", return_value="changed-engine"), patch("main.plan_case", wraps=plan_case) as planner:
            self.assertEqual(self.run_cli(), 0)
            self.assertEqual(planner.call_count, 2)

    def test_corrupt_payload_is_replaced_by_recomputation(self):
        self.assertEqual(self.run_cli(), 0)
        with closing(sqlite3.connect(self.checkpoint)) as db, db:
            db.execute("UPDATE completed SET payload='bad' WHERE case_id=?", (self.rows[0]["case_id"],))
        with patch("main.plan_case", wraps=plan_case) as planner:
            self.assertEqual(self.run_cli(), 0)
            self.assertEqual(planner.call_count, 1)
        self.assertEqual(self.records()[-1]["usage"]["resumed_cases"], 1)

    def test_dispatch_cap_persists_across_restarts(self):
        with Checkpoints(self.checkpoint, "same-run") as state:
            self.assertTrue(state.reserve_dispatch(2))
        with Checkpoints(self.checkpoint, "same-run") as state:
            self.assertTrue(state.reserve_dispatch(2))
            self.assertFalse(state.reserve_dispatch(2))
        with Checkpoints(self.checkpoint, "new-run") as state:
            self.assertEqual(state.dispatches(), 0)

    def test_typed_validation_rejects_unsupported_source_id(self):
        store = EvidenceStore(DATASET, self.requests_path)
        request = store.marketing_requests()[0]
        run = plan_case(request, store)
        faulty = run.plan.model_copy(update={"evidence_refs_json": [
            *run.plan.evidence_refs_json, EvidenceRef(source_id="invented-source", detail="Unlinked claim"),
        ]})
        with self.assertRaises(PlanError):
            validate_plan(faulty, request, set(run.verified_source_ids))

    def test_evidence_fingerprint_covers_media_and_sqlite_wal(self):
        p = self.root / "media"
        p.mkdir()
        asset = p / "test.bin"
        asset.write_bytes(b"initial")
        first = evidence_version(self.root)
        asset.write_bytes(b"changed")
        second = evidence_version(self.root)
        self.assertNotEqual(first, second)
        (self.root / "ads.sqlite-wal").write_bytes(b"changed records")
        self.assertNotEqual(second, evidence_version(self.root))
