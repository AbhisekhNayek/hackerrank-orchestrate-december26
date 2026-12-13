import csv
import io
import json
import unittest
from pathlib import Path

from pydantic import ValidationError

from agent import plan_case
from evaluation.contract import check_contract
from providers.mock import MockProvider
from schemas import CSV_COLUMNS, Allocation, Metric, ProposedComparison
from tools.csv_io import read_plans, read_requests, write_plans
from tools.evidence import EvidenceStore
from decimal import Decimal

DATASET = Path(__file__).resolve().parents[2] / "dataset"


class ContractTests(unittest.TestCase):
    def test_all_worked_rows_validate(self):
        requests = read_requests(DATASET / "sample_marketing_requests.csv")
        plans = list(read_plans(DATASET / "sample_output.csv"))
        self.assertEqual(len(plans), 37)
        self.assertEqual(check_contract(requests, plans), [])
        with (DATASET / "output.csv").open(newline="", encoding="utf-8") as template:
            self.assertEqual(tuple(next(csv.reader(template))), CSV_COLUMNS)

    def test_pending_and_confirmed_zero_are_distinct(self):
        pending = Metric(name="count", value=None, unit="orders", status="pending")
        confirmed = Metric(name="count", value=0, unit="orders", status="confirmed")
        self.assertIsNone(pending.value)
        self.assertEqual(confirmed.value, 0)
        with self.assertRaises(ValidationError):
            Metric(name="count", value=0, unit="orders", status="pending")

    def test_wrong_json_types_and_partial_test_quote_are_rejected(self):
        with self.assertRaises(ValidationError):
            Allocation(ad_variant_id="ad", scope={"scope_id": "scope"}, allocation_usd="42")
        with self.assertRaises(ValidationError):
            ProposedComparison(status="proposed", comparison_id=None, arms=["A", "B"], varied=["copy"],
                               held_fixed=["scope"], decision_rule="Wait for both metrics", estimated_cost_usd=1)

    def test_api_reconciles_budget_and_emits_exact_columns(self):
        request = read_requests(DATASET / "sample_marketing_requests.csv")[0]
        run = plan_case(request, EvidenceStore(DATASET))
        self.assertEqual(run.intent.reason, "deterministic")
        self.assertTrue(run.plan.allocations_json)
        self.assertEqual(check_contract([request], [run.plan]), [])
        self.assertTrue(run.delivery_ids)
        handle = io.StringIO()
        write_plans(handle, [run.plan])
        self.assertNotIn("\r", handle.getvalue())
        handle.seek(0)
        reader = csv.DictReader(handle)
        self.assertEqual(tuple(reader.fieldnames), CSV_COLUMNS)
        row = next(reader)
        self.assertEqual(sum(Decimal(str(item["allocation_usd"])) for item in json.loads(row["allocations_json"]))
                         + Decimal(row["unallocated_budget_usd"]), request.budget_usd)

    def test_mock_response_and_fallback_leave_spend_unchanged(self):
        request = read_requests(DATASET / "sample_marketing_requests.csv")[0]
        store = EvidenceStore(DATASET)
        question = "What would a future experiment look like?"
        request = request.model_copy(update={"question": question})
        mock = MockProvider(['{"experiment_excerpt":"What would a future experiment look like?"}',
                             '{"experiment_excerpt":"Spend $500 and use an invented experiment."}'])
        accepted = plan_case(request, store, mock)
        invalid = plan_case(request, store, mock)
        self.assertEqual(accepted.intent.value.experiment_excerpt, question)
        self.assertEqual(invalid.intent.reason, "ungrounded_intent")
        self.assertEqual(accepted.plan.allocations_json, invalid.plan.allocations_json)
        self.assertTrue(any(c.status == "proposed" for c in accepted.plan.comparisons_json))
        self.assertFalse(any(c.status == "proposed" for c in invalid.plan.comparisons_json))
