"""Release-backed regressions for previously omitted decision explanations."""

import re
import unittest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from agent import plan_case
from engine.diagnostics import explain_diagnostics
from tools.evidence import EvidenceStore
from tools.evidence_models import OutcomeReport, SecondaryReport
from tools.report_selection import outcome_status, secondary_status


ROOT = Path(__file__).resolve().parents[2] / "dataset"


class JudgeRegressions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scored = EvidenceStore(ROOT)
        cls.requests = cls.scored.marketing_requests()

    def test_reference_rates_use_release_denominators_and_publication_windows(self):
        observed = set()
        for req in self.requests:
            match = re.search(r"(delivery_\d+) as the reference extract", req.question)
            if not match:
                continue
            bundle = self.scored.for_request(req)
            named = match[1]
            delivery = next(d for d in (*bundle.client_deliveries, *bundle.peer_deliveries) if d.delivery_id == named)
            rows = {r.event: r for r in bundle.outcome_reports if r.delivery_id == named}
            text, sources = explain_diagnostics(bundle)
            event = next(e for e in ("outbound_click", "landing_engaged_session", "engagement_interaction") if e in rows)
            observed.add(event)
            row = rows[event]
            den = rows["landing_page_session"].count if event == "landing_engaged_session" else delivery.impressions
            self.assertIn(f"{row.count} {event} / {den}", text)
            self.assertIn(row.report_id, sources)
            if event == "landing_engaged_session":
                self.assertIn("incomplete reporting", text)
                self.assertIn(rows["landing_page_session"].report_id, sources)
            if "pooled across" in row.measurement_definition:
                self.assertIn("different measurement definitions", text)
            if event == "engagement_interaction":
                self.assertIn("different measured events", text)
        self.assertEqual(len(observed), 3)

    def test_deck_credit_is_not_substituted_for_the_served_outcome(self):
        req = next(r for r in self.requests if "performance deck credits" in r.question)
        b = self.scored.for_request(req)
        deck = next(r for r in b.outcome_reports if r.event == "planning_deck_credited_outcomes")
        d = next(d for d in b.client_deliveries if d.delivery_id == deck.delivery_id)
        final = next(r for r in b.outcome_reports if r.delivery_id == d.delivery_id and r.event == req.success_event)
        text, sources = explain_diagnostics(b)
        self.assertIn(f"planning deck credits {deck.count}", text)
        self.assertIn(f"{d.delivery_id} served {d.ad_id}", text)
        self.assertIn(f"{final.count} confirmed", text)
        self.assertTrue({deck.report_id, final.report_id}.issubset(sources))

    def test_breakdown_and_funnel_trace_deliveries(self):
        for phrase, expected in (("which breakdown matters", "per qualifying outcome"),
                                 ("final result disagree", "funnel activity")):
            req = next(r for r in self.requests if phrase in r.question.lower())
            b = self.scored.for_request(req)
            text, sources = explain_diagnostics(b)
            self.assertIn(expected, text)
            self.assertTrue(any(d.delivery_id in sources for d in b.client_deliveries))
            if phrase.startswith("final"):
                self.assertTrue(any(r.report_id in sources for r in b.outcome_reports if r.stage == "funnel"))

    def test_draft_instruction_quotes_control_and_supplies_new_sentence(self):
        store = EvidenceStore(ROOT, ROOT / "sample_marketing_requests.csv")
        for phrase in ("testable sentence", "sentence about verification", "verification-message test"):
            req = next(r for r in store.marketing_requests() if phrase in r.question)
            run = plan_case(req, store)
            proposal = next(p for p in run.plan.comparisons_json if p.status == "proposed")
            rec = next(r for r in run.plan.creative_recommendations_json if r.proposed_change == proposal.arms[1])
            ad = next(a for a in run.evidence.client_ads if a.ad_id == rec.ad_variant_id)
            self.assertIn(rec.reference, ad.ad_copy)
            self.assertIn(ad.ad_id, proposal.arms[0])
            self.assertIn("“", rec.proposed_change)

    def test_positive_counts_and_measured_zero_before_settlement(self):
        cutoff = date(2026, 2, 12)
        later = cutoff + timedelta(days=1)
        out = OutcomeReport("report", "delivery", "sale", "outcome", 4, cutoff, later, None)
        sec = SecondaryReport("guard", "delivery", "return", 0, 10, 7, cutoff, later)
        for report, check in ((out, outcome_status), (sec, secondary_status)):
            self.assertEqual(check(report, as_of=cutoff), "pending")
            self.assertEqual(check(report, as_of=later), "confirmed")
            self.assertEqual(check(replace(report, reported_on=later), as_of=cutoff), "unavailable")

    def test_named_peer_offer_selects_its_actual_creative_and_delivery(self):
        store = EvidenceStore(ROOT, ROOT / "sample_marketing_requests.csv")
        req = next(r for r in store.marketing_requests() if "bundled incentive" in r.question)
        run = plan_case(req, store)
        correct = next(a for a in run.evidence.peer_ads if "free delivery" in (a.ad_copy or "").lower())
        refs = {r.source_id for r in run.plan.evidence_refs_json}
        self.assertIn(correct.ad_id, refs)
        self.assertTrue(any(d.ad_id == correct.ad_id and d.delivery_id in refs for d in run.evidence.peer_deliveries))

    def test_offline_timed_opener_cites_telemetry_without_claiming_visual_inspection(self):
        store = EvidenceStore(ROOT, ROOT / "sample_marketing_requests.csv")
        req = next(r for r in store.marketing_requests() if "opening-shot test with a timestamp" in r.question)
        run = plan_case(req, store)
        rec = next(r for r in run.plan.creative_recommendations_json if r.element == "opening shot test")
        seg = next(s for s in run.evidence.video_segments if s.segment_report_id == rec.source_id)
        self.assertGreater(seg.segment_start_ms, 0)
        self.assertIn("requires inspection", rec.reference)
        self.assertIn("Inspect the original", rec.proposed_change)
