"""Adversarial submissions with internally consistent CSV and trace copies."""

import copy
import io
import json
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory

from evaluation.audit import evaluate
from evaluation.main import read_csv, read_requests, read_trace
from evaluation.reporting import measured_usage
from evaluation.sources import Release
from main import main as plan
from schemas import Allocation, CampaignPlan, EvidenceRef, ScopeRef
from tools.csv_io import write_plans


DATASET = Path(__file__).resolve().parents[2] / "dataset"


class EvaluatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.root = Path(scratch.name)
        path = cls.root / "sample.csv"
        trace = cls.root / "sample.jsonl"
        with redirect_stderr(io.StringIO()):
            exit_code = plan(["--offline", "--sample", "--output", str(path), "--trace", str(trace),
                              "--checkpoint", str(cls.root / "checkpoint.sqlite")])
        if exit_code:
            raise AssertionError("Could not generate release sample artifacts")
        cls.errors = []
        cls.plans = read_csv(path, cls.errors)
        cls.traces, cls.summary = read_trace(trace, cls.errors)
        cls.release = Release(DATASET)
        cls.requests = read_requests(DATASET / "sample_marketing_requests.csv")

    def submit(self, baseline, change_plan=None, change_trace=None):
        raw_plan = self.plans[baseline].model_copy(deep=True)
        trace = copy.deepcopy(self.traces[baseline])
        if change_plan:
            change_plan(raw_plan)
        trace["final_plan"] = raw_plan.model_dump(mode="json", exclude_unset=True)
        self.assertEqual(trace["validation"]["status"], "passed")
        if change_trace:
            change_trace(trace)
        csv_path = self.root / "candidate.csv"
        with csv_path.open("w", encoding="utf-8", newline="") as f:
            write_plans(f, [raw_plan])
        trace_path = self.root / "candidate.jsonl"
        trace_path.write_text(json.dumps(trace) + "\n" + json.dumps(self.summary) + "\n", encoding="utf-8")
        errors = []
        plans = read_csv(csv_path, errors)
        traces, summary = read_trace(trace_path, errors)
        self.assertFalse(errors)
        self.assertIsInstance(plans[baseline], CampaignPlan)
        result = evaluate(self.release.case(self.requests[baseline]), plans[baseline], traces[baseline], summary["run_key"])
        self.assertNotIn("trace_output", {i.code for i in result.failures})
        return result

    def test_real_sample_baselines_and_measured_usage(self):
        self.assertFalse(self.errors)
        self.assertEqual(len(self.requests), 37)
        self.assertEqual(self.requests.keys(), self.plans.keys())
        for case, req in self.requests.items():
            with self.subTest(case=case):
                audit = evaluate(self.release.case(req), self.plans[case], self.traces[case], self.summary["run_key"])
                self.assertFalse(audit.failures)
        usage, discrepancies = measured_usage(self.traces, self.summary)
        self.assertFalse(discrepancies)
        self.assertEqual(usage["api_calls"], 0)
        self.assertIsNone(usage["total_tokens"])
        tampered = copy.deepcopy(self.summary)
        tampered["usage"]["api_calls"] += 1
        self.assertIn("api_calls", measured_usage(self.traces, tampered)[1])

    def test_overspending(self):
        case = next(k for k, p in self.plans.items() if p.allocations_json)

        def overspend(p):
            p.allocations_json[0].allocation_usd = float(self.requests[case].budget_usd + 1)

        self.assertIn("overspending", {f.code for f in self.submit(case, overspend).failures})

    def test_future_evidence_in_trace_and_output(self):
        case, report = next((k, row) for k, req in self.requests.items()
                            for row in self.release.records["secondary_reports"]
                            if row["reported_on"] > req.as_of.isoformat()
                            and row["delivery_id"] in self.release.case(req).deliveries)
        identifier = report["report_id"]

        def cite(p):
            p.evidence_refs_json.append(EvidenceRef(source_id=identifier, detail="Claims confirmation."))

        def retrieve(t):
            step = next(s for s in t["retrievals"] if s["tool"] == "secondary_reports")
            step["retrieved_source_ids"].append(identifier)
            step["selected_source_ids"].append(identifier)

        self.assertIn("future_evidence", {f.code for f in self.submit(case, cite, retrieve).failures})
        self.assertIn("future_evidence", {f.code for f in self.submit(case, change_trace=retrieve).failures})

    def test_invalid_citation(self):
        case = next(iter(self.requests))

        def cite(p):
            p.evidence_refs_json.append(EvidenceRef(source_id="report_fake", detail="Fabricated source."))

        self.assertIn("invalid_source", {f.code for f in self.submit(case, cite).failures})

    def test_ineligible_placement(self):
        case, delivery = next((k, d) for k, req in self.requests.items() if self.plans[k].unallocated_budget_usd >= 1
                              for d in self.release.case(req).deliveries.values()
                              if not self.release.scopes[d["scope_id"]]["eligible"])

        def fund(p):
            p.allocations_json.append(Allocation(ad_variant_id=delivery["ad_id"],
                                                 scope=ScopeRef(scope_id=delivery["scope_id"]), allocation_usd=1))
            p.unallocated_budget_usd -= 1

        findings = {f.code for f in self.submit(case, fund).failures}
        self.assertIn("ineligible_placement", findings)
        self.assertNotIn("budget_reconciliation", findings)

    def test_incorrect_metric_arithmetic(self):
        case, index = next((k, i) for k, p in self.plans.items() for i, m in enumerate(p.decision_metrics_json)
                           if m.primary.status == m.secondary.status == "confirmed")

        def change_metrics(p):
            m = p.decision_metrics_json[index]
            m.primary.value += 10
            m.secondary.value += 1

        findings = {f.code for f in self.submit(case, change_metrics).failures}
        self.assertTrue({"primary_arithmetic", "secondary_arithmetic"}.issubset(findings))

    def test_unsupported_causal_claim(self):
        case, index = next((k, i) for k, p in self.plans.items() for i, r in enumerate(p.comparisons_json)
                           if r.status == "analyzed" and r.interpretation in {"combined_treatment", "confounded"})

        def claim(p):
            record = p.comparisons_json[index]
            record.interpretation = "isolated_element"
            record.finding = "The opening alone caused the improvement in qualifying outcomes."

        self.assertIn("unsupported_causality", {f.code for f in self.submit(case, claim).failures})

    def test_test_funding_and_reliance_on_both_arms(self):
        case, index = next((k, i) for k, p in self.plans.items() for i, r in enumerate(p.comparisons_json)
                           if r.status == "proposed" and r.estimated_cost_usd is not None
                           and r.control_media_usd is not None)

        def change_quote(p):
            record = p.comparisons_json[index]
            record.estimated_cost_usd += 1
            record.fits_budget = not record.fits_budget

        self.assertIn("test_affordability", {f.code for f in self.submit(case, change_quote).failures})
