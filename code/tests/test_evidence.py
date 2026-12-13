import sqlite3
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from agent import plan_case
from main import _case_trace
from schemas import CampaignRequest
from tools.evidence import EvidenceStore

DATASET = Path(__file__).resolve().parents[2] / "dataset"
CUTOFF = date(2026, 1, 10)


def request() -> CampaignRequest:
    return CampaignRequest(
        case_id="current", campaign_id="client", question="Book qualified deliveries.", as_of=CUTOFF,
        decision_deadline=date(2026, 1, 15), budget_usd=80, objective="cost_per_outcome",
        success_event="qualifying_order", outcome_value_usd=None, incentive_cost_usd=None,
        secondary_metric="seven_day_returns", secondary_operator="<=", secondary_limit_pct=5,
    )


def scope(scope_id, case_id, eligible):
    return (scope_id, case_id, "US", "City", "Adults", "platform", "feed", None, None, "en", None, eligible, None)


def delivery(delivery_id, scope_id, ad_id, delivered="2026-01-04"):
    return (delivery_id, scope_id, delivered, 50, 5, None, None, 12.0, ad_id)


def outcome(report_id, delivery_id, count, published, event="qualifying_order", stage="outcome", settles=None,
            definition=None):
    return (report_id, delivery_id, event, stage, count, published, settles, definition)


def secondary(report_id, delivery_id, numerator, published, denominator=20, window_days=7, settles=None,
              metric="seven_day_returns"):
    return (report_id, delivery_id, metric, numerator, denominator, window_days, published, settles)


def member(comparison_id, arm_id, delivery_id, published="2026-01-10"):
    return (comparison_id, arm_id, delivery_id, "assignment", "text", "audience", published)


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / "campaign_briefs").mkdir()
        (root / "campaign_briefs" / "client.md").write_text("# Client\n- **Campaign ID** `client`\n", encoding="utf-8")
        records = {
            "case_scopes": [scope("local", "current", 1), scope("closed", "current", 0),
                            scope("cross", "another_case", 1), scope("peer_scope", None, None)],
            "ads": [("ad_a", "client", "Copy", "Buy", "", "campaign", "Brand"),
                    ("ad_b", "client", "Copy B", None, "one.jpg\ntwo.jpg", "campaign", "Brand"),
                    ("other", "other_campaign", None, None, "", "campaign", "Other"),
                    ("peer_ad", "client", "Peer", None, "", "peer", "Peer"),
                    ("wrong_peer", "other_campaign", "Peer", None, "", "peer", "Wrong Peer")],
            "delivery_report": [delivery("d_a", "local", "ad_a"), delivery("d_b", "local", "ad_b"),
                                delivery("d_b2", "local", "ad_b"), delivery("d_partial", "closed", "ad_b"),
                                delivery("future", "local", "ad_a", "2026-01-11"), delivery("cross", "cross", "ad_a"),
                                delivery("wrong_client", "local", "other"), delivery("peer", "peer_scope", "peer_ad"),
                                delivery("unrelated_peer", "peer_scope", "wrong_peer")],
            "outcome_reports": [outcome("o_old", "d_a", 4, "2026-01-08"), outcome("o_zero", "d_a", 0, "2026-01-10"),
                                outcome("o_late", "d_a", 8, "2026-01-11"),
                                outcome("o_b", "d_b", None, "2026-01-10", settles="2026-01-12"),
                                outcome("wrong_stage", "d_b2", 17, "2026-01-10", stage="funnel"),
                                outcome("wrong_event", "d_b2", 19, "2026-01-10", event="started_order"),
                                outcome("outcome_partial", "d_partial", 3, "2026-01-10", definition="Partial export."),
                                outcome("o_cross", "cross", 10, "2026-01-10"),
                                outcome("o_future_delivery", "future", 11, "2026-01-10"),
                                outcome("o_peer", "peer", 9, "2026-01-10", event="peer_order")],
            "secondary_reports": [secondary("s_old", "d_a", 1, "2026-01-08"),
                                   secondary("s_zero", "d_a", 0, "2026-01-10"),
                                   secondary("s_late", "d_a", 3, "2026-01-11"),
                                   secondary("s_old_b", "d_b", 1, "2026-01-09"),
                                   secondary("s_b", "d_b", None, "2026-01-10", settles="2026-01-12"),
                                   secondary("s_missing", "d_b2", 0, "2026-01-10", denominator=0),
                                   secondary("s_partial", "d_partial", 1, "2026-01-10", window_days=3)],
            "ad_limits": [("limit_old", "local", "ad_a", 50, None, "2026-01-02", "2026-01-02", "draft"),
                          ("limit_active", "local", "ad_a", 0, 0, "2026-01-10", "2026-01-10", "closed"),
                          ("limit_future_start", "local", "ad_a", 70, None, "2026-01-11", "2026-01-10", "next window"),
                          ("limit_future_report", "local", "ad_a", 90, None, "2026-01-10", "2026-01-11", "reported later"),
                          ("limit_cross", "cross", "ad_a", 70, None, "2026-01-09", "2026-01-09", "other case")],
            "ab_tests": [member("completed", "control", "d_a"), member("completed", "variant", "d_b"),
                         member("completed", "variant", "d_b2"), member("future_comparison", "control", "d_a"),
                         member("future_comparison", "variant", "d_b", "2026-01-11"),
                         member("unscoped_comparison", "control", "d_a"), member("unscoped_comparison", "variant", "cross")],
            "video_segment_metrics": [("clip_old", "d_a", 0, 1000, 12, 10, 1, "2026-01-09"),
                                      ("clip_latest", "d_a", 0, 1000, 14, 10, 1, "2026-01-10"),
                                      ("clip_future", "d_a", 0, 1000, 16, 12, 1, "2026-01-11")],
        }
        for table, rows in records.items():
            original = (DATASET / f"{table}.sqlite").resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(original, uri=True)) as source:
                ddl = source.execute("SELECT sql FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone()[0]
            with closing(sqlite3.connect(root / f"{table}.sqlite")) as db, db:
                db.execute(ddl)
                marks = ", ".join("?" for _ in rows[0])
                db.executemany(f'INSERT INTO "{table}" VALUES ({marks})', rows)
        cls.store = EvidenceStore(root)
        cls.bundle = cls.store.for_request(request())

    def test_cutoff_is_inclusive_and_excludes_future_data(self):
        bundle = self.bundle
        self.assertNotIn("future", {row.delivery_id for row in bundle.client_deliveries})
        self.assertNotIn("o_future_delivery", {row.report_id for row in bundle.outcome_reports})
        self.assertFalse(any(row.reported_on > CUTOFF for row in bundle.outcome_reports + bundle.secondary_reports))
        self.assertEqual([row.segment_report_id for row in bundle.video_segments], ["clip_latest"])
        observed = {source for step in bundle.retrievals for source in step.retrieved_source_ids}
        self.assertTrue({"o_late", "s_late", "clip_future", "future_comparison"}.isdisjoint(observed))

    def test_latest_reports_supersede_old_snapshots(self):
        self.assertEqual([row.report_id for row in self.bundle.outcome_reports if row.delivery_id == "d_a"], ["o_zero"])
        self.assertEqual([row.report_id for row in self.bundle.secondary_reports if row.delivery_id == "d_a"], ["s_zero"])
        self.assertEqual([row.report_id for row in self.bundle.secondary_reports if row.delivery_id == "d_b"], ["s_b"])
        step = next(step for step in self.bundle.retrievals if step.tool == "outcome_reports")
        self.assertIn("o_old", step.retrieved_source_ids)
        self.assertNotIn("o_old", step.selected_source_ids)

    def test_pending_missing_and_partial_states(self):
        primary = {item.delivery_id: item for item in self.bundle.success_outcomes}
        secondary_by_delivery = {item.delivery_id: item for item in self.bundle.requested_secondary}
        self.assertEqual(primary["d_b"].status, "pending")
        self.assertEqual(primary["d_b"].report.settles_on, date(2026, 1, 12))
        self.assertEqual(secondary_by_delivery["d_b"].status, "pending")
        self.assertEqual(primary["d_b2"].status, "unavailable")
        self.assertEqual(secondary_by_delivery["d_b2"].status, "unavailable")
        self.assertEqual(primary["d_partial"].status, "partial_window")
        self.assertEqual(secondary_by_delivery["d_partial"].status, "partial_window")
        later = self.store.for_request(request().model_copy(update={"as_of": date(2026, 1, 13)}))
        self.assertEqual({item.delivery_id: item.status for item in later.success_outcomes}["d_b"], "pending")

    def test_confirmed_zero_is_numeric_and_distinct_from_missing(self):
        primary = next(item for item in self.bundle.success_outcomes if item.delivery_id == "d_a")
        guardrail = next(item for item in self.bundle.requested_secondary if item.delivery_id == "d_a")
        self.assertEqual((primary.status, primary.report.count), ("confirmed", 0))
        self.assertEqual((guardrail.status, guardrail.report.numerator), ("confirmed", 0))

    def test_case_and_campaign_joins_and_peer_separation(self):
        self.assertEqual({row.scope_id for row in self.bundle.scopes}, {"local", "closed"})
        self.assertEqual({row.delivery_id for row in self.bundle.client_deliveries}, {"d_a", "d_b", "d_b2", "d_partial"})
        self.assertEqual([row.delivery_id for row in self.bundle.peer_deliveries], ["peer"])
        self.assertEqual([row.ad_id for row in self.bundle.peer_ads], ["peer_ad"])
        self.assertTrue(all(row.ad_source == "campaign" for row in self.bundle.client_ads))
        with self.store.tools_for(request()) as tools:
            self.assertFalse(tools.outcome_reports(delivery_id="cross"))
            self.assertFalse(tools.video_segment_metrics(delivery_id="d_a') OR 1=1 --"))
            self.assertFalse(tools.delivery_reports(scope_id="cross"))
            self.assertEqual(tools.ad_catalog(ad_id="ad_b")[0].media_paths, ("one.jpg", "two.jpg"))
            with self.assertRaises(sqlite3.OperationalError):
                tools.db.execute("DELETE FROM main.case_scopes")

    def test_effective_and_reported_limits_must_both_be_current(self):
        self.assertEqual([(limit.limit_id, limit.max_spend_usd, limit.remaining_capacity) for limit in self.bundle.ad_limits],
                         [("limit_active", 0, 0)])
        trace = next(step for step in self.bundle.retrievals if step.tool == "ad_limits")
        self.assertEqual(set(trace.retrieved_source_ids), {"limit_active", "limit_old"})
        self.assertEqual(trace.selected_source_ids, ("limit_active",))

    def test_success_event_and_stage_must_both_match(self):
        item = next(item for item in self.bundle.success_outcomes if item.delivery_id == "d_b2")
        self.assertEqual(item.status, "unavailable")
        self.assertIsNone(item.report)
        self.assertEqual({row.report_id for row in self.bundle.outcome_reports if row.delivery_id == "d_b2"},
                         {"wrong_stage", "wrong_event"})

    def test_complete_comparison_preserves_both_arms_and_every_member(self):
        comparison, = self.bundle.comparisons
        self.assertEqual(comparison.comparison_id, "completed")
        self.assertEqual({arm.arm_id: tuple(row.delivery_id for row in arm.members) for arm in comparison.arms},
                         {"control": ("d_a",), "variant": ("d_b", "d_b2")})

    def test_agent_trace_records_the_retrieval_and_maturity(self):
        trace = _case_trace(plan_case(request(), self.store))
        self.assertEqual(trace["as_of"], CUTOFF.isoformat())
        self.assertTrue(all(row["parameters"]["as_of"] == CUTOFF.isoformat() for row in trace["retrievals"]))
        traced = next(row for row in trace["report_states"] if row["report_id"] == "o_b")
        self.assertEqual((traced["status"], traced["settles_on"]), ("pending", "2026-01-12"))


class ReleaseEvidenceTests(unittest.TestCase):
    def test_release_signed_and_operational_snapshots_are_distinguished(self):
        store = EvidenceStore(DATASET)
        cases = [row for row in store.marketing_requests() if "signed seven-day reconciliation" in row.question]
        self.assertTrue(cases)
        for row in cases:
            bundle = store.for_request(row)
            confirmed = [item.report for item in bundle.success_outcomes if item.status == "confirmed"]
            self.assertTrue(confirmed)
            self.assertTrue(all("Signed seven-day reconciliation" in item.measurement_definition for item in confirmed))
            step = next(step for step in bundle.retrievals if step.tool == "outcome_reports")
            self.assertGreater(len(step.retrieved_source_ids), len(step.selected_source_ids))

    def test_release_partial_audit_preserves_the_original_null(self):
        store = EvidenceStore(DATASET)
        cases = [row for row in store.marketing_requests() if "fixed 100-checkout cohort" in row.question]
        self.assertTrue(cases)
        for row in cases:
            bundle = store.for_request(row)
            item, = (item for item in bundle.requested_secondary if item.status == "partial_window")
            self.assertIsNone(item.report.numerator)
            self.assertEqual(item.partial_review.source_id, row.case_id)
            self.assertEqual(item.partial_review.reviewed + item.partial_review.unresolved, item.report.denominator)
