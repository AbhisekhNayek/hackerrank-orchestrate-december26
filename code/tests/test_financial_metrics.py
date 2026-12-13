import unittest
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from engine.arithmetic import TestSlot, break_even_units, failure_headroom
from engine.case_metrics import calculate_case
from engine.performance import PerformanceEngine
from engine.scenarios import booking_metrics, unresolved_outcomes
from engine.terms import booking, historical_terms, test_timelines as signed_test_timelines
from evaluation.worked_metrics import compare_samples
from schemas import CampaignRequest
from tools.evidence import EvidenceStore
from tools.evidence_models import (
    AdLimit, CampaignBrief, CaseScope, ComparisonArm, ComparisonMember, CompletedComparison, Delivery,
    EvidenceBundle, OutcomeReport, SecondaryReport,
)
from tools.report_selection import primary_results, secondary_results

DAY = date(2026, 8, 10)
DATASET = Path(__file__).resolve().parents[2] / "dataset"


def bundle(counts=(3, 4), spend=("10.25", "29.75"), audit=((1, 5), (2, 95)),
           windows=(7, 7), definitions=(None, None), **fields):
    config = dict(case_id="request", campaign_id="campaign", question="Calculate retained units.", as_of=DAY,
                  decision_deadline=DAY + timedelta(days=2), budget_usd=100, objective="cost_per_outcome",
                  success_event="retained_unit", outcome_value_usd=None, incentive_cost_usd=None,
                  secondary_metric="seven_day_returns", secondary_operator="<=", secondary_limit_pct=5)
    req = CampaignRequest(**{**config, **fields})
    scope = CaseScope("market", "request", "US", "North", "customers", "web", "feed",
                      None, None, None, None, True, None, ("first", "second"))
    deliveries, outcomes, reviews, members = [], [], [], []
    for i, key in enumerate(scope.delivery_ids):
        deliveries.append(Delivery(key, scope.scope_id, DAY, 100, 3, None, None, Decimal(spend[i]), "variant"))
        outcomes.append(OutcomeReport("count-" + key, key, req.success_event, "outcome", counts[i], DAY,
                                      DAY + timedelta(days=1) if counts[i] is None else None, definitions[i]))
        n, d = audit[i]
        reviews.append(SecondaryReport("audit-" + key, key, req.secondary_metric, n, d, windows[i], DAY,
                                       DAY + timedelta(days=1) if n is None else None))
        members.append(ComparisonMember("trial", "assigned", key, "disjoint subjects", "copy", "matched audit window", DAY))
    deliveries, outcomes, reviews = tuple(deliveries), tuple(outcomes), tuple(reviews)
    return EvidenceBundle(req, CampaignBrief("campaign", "campaign_briefs/brief.md", "Retained units"), (scope,),
                          (), deliveries, (), (), (), outcomes, reviews,
                          primary_results(deliveries, outcomes, req.success_event), secondary_results(deliveries, reviews, req),
                          (), (CompletedComparison("trial", (ComparisonArm("assigned", tuple(members)),)),), (), ())


class HistoricalMetricsTests(unittest.TestCase):
    def test_weighted_pool_exact_spend_counts_and_provenance(self):
        group = PerformanceEngine(bundle()).cohort(["first", "second"], pooling_source="trial")
        self.assertEqual(group.count, 7)
        self.assertEqual(group.spend, Decimal("40.00"))
        self.assertAlmostEqual(group.cost.value, 40 / 7)
        self.assertEqual(group.efficiency.value, 7 / 40)
        self.assertEqual((group.secondary.value, group.secondary.numerator, group.secondary.denominator), (3, 3, 100))
        self.assertEqual({r["report_id"] for r in group.cost.inputs["deliveries"]}, {"count-first", "count-second"})
        self.assertTrue({"trial", "first", "second", "audit-first", "audit-second"} <= set(group.secondary.source_ids))

    def test_unknown_peer_duplicate_and_unauthorized_pools_rejected(self):
        e = PerformanceEngine(bundle())
        for ids in ([], ["first", "first"], ["first", "second"]):
            with self.assertRaises(ValueError):
                e.cohort(ids)
        with self.assertRaises(KeyError):
            e.cohort(["peer"])

    def test_pending_pool_never_confirms_a_partial_sum(self):
        group = PerformanceEngine(bundle(counts=(3, None), audit=((1, 5), (None, 95)))).cohort(
            ["first", "second"], pooling_source="trial")
        self.assertEqual((group.cost.status, group.cost.value), ("pending", None))
        self.assertEqual((group.qualifying.lower_bound, group.qualifying.upper_bound), (3, None))
        self.assertEqual((group.secondary.status, group.secondary.meets_limit), ("pending", None))

    def test_zero_outcomes_spend_and_denominator(self):
        data = bundle(counts=(0, 2), spend=("10", "0"), objective="max_confirmed_outcomes", audit=((0, 10), (0, 0)))
        a, b = (PerformanceEngine(data).cohort([i]) for i in ("first", "second"))
        self.assertEqual((a.primary.value, a.primary.status, a.efficiency.value), (0, "confirmed", 0))
        self.assertEqual((a.cost.value, a.cost.status), (None, "unavailable"))
        self.assertEqual((a.secondary.value, a.secondary.meets_limit), (0, True))
        self.assertEqual((b.efficiency.value, b.secondary.value, b.secondary.meets_limit), (None, None, None))
        self.assertEqual(b.cost.value, 0)

    def test_guardrail_uses_exact_unrounded_rate_both_directions(self):
        for operator, den, limit, expected in (("<=", 3, "33.33", False), (">=", 3, "33.34", False),
                                                ("<=", 4, "25", True), (">=", 4, "25", True)):
            with self.subTest(operator=operator, denominator=den, limit=limit):
                b = bundle(audit=((1, den), (1, 2)), secondary_operator=operator, secondary_limit_pct=limit)
                self.assertIs(PerformanceEngine(b).cohort(["first"]).secondary.meets_limit, expected)

    def test_partial_and_different_windows(self):
        e = PerformanceEngine(bundle(windows=(3, 7), definitions=("Partial export.", None)))
        c = e.cohort(["first"])
        self.assertEqual((c.primary.status, c.secondary.status, c.secondary.meets_limit),
                         ("partial_window", "partial_window", None))
        pooled = e.cohort(["first", "second"], pooling_source="trial")
        self.assertEqual((pooled.secondary.status, pooled.secondary.value), ("unavailable", None))

    def test_exact_event_stage_definition_and_expected_settlement(self):
        b = bundle(question='The measurement_definition must be "signed unique units".',
                   definitions=("signed unique units", "dashboard sessions"))
        e = PerformanceEngine(b)
        self.assertEqual(e.cohort(["first"]).count, 3)
        self.assertIsNone(e.cohort(["second"]).count)
        current = b.success_outcomes[0]
        for override, state in (({"event": "starts"}, "unavailable"), ({"stage": "funnel"}, "unavailable"),
                                ({"settles_on": DAY + timedelta(days=1)}, "pending")):
            record = replace(current, report=replace(current.report, **override))
            c = PerformanceEngine(replace(b, success_outcomes=(record,))).cohort(["first"])
            self.assertEqual((c.primary.value, c.primary.status), (None, state))

    def test_future_report_and_delivery_provenance_are_excluded_at_calculation_boundary(self):
        b = bundle()
        actual, later = b.client_deliveries
        first_outcome, second_outcome = b.success_outcomes
        first_audit, second_audit = b.requested_secondary
        future = DAY + timedelta(days=1)
        b = replace(b, client_deliveries=(actual, replace(later, delivery_date=future)),
                    success_outcomes=(replace(first_outcome, report=replace(first_outcome.report, reported_on=future)),
                                      second_outcome),
                    requested_secondary=(replace(first_audit, report=replace(first_audit.report, reported_on=future)),
                                         second_audit))
        c = calculate_case(b)
        row, = c.placements
        self.assertEqual(row.delivery_ids, ["first"])
        self.assertEqual((row.primary.status, row.secondary.status), ("unavailable", "unavailable"))
        self.assertNotIn("count-first", row.primary.source_ids)
        self.assertNotIn("audit-first", row.secondary.source_ids)
        self.assertEqual(row.primary.inputs["as_of"], DAY.isoformat())
        self.assertEqual(c.case_calculations, [])

    def test_invalid_partial_secondary_counts_never_produce_zero(self):
        for numerator, denominator in ((11, 10), (-1, 10), (0, -3)):
            with self.subTest(numerator=numerator, denominator=denominator):
                b = bundle(windows=(3, 7), audit=((numerator, denominator), (0, 2)))
                c = PerformanceEngine(b).cohort(["first"])
                self.assertEqual((c.secondary.value, c.secondary.status, c.secondary.meets_limit),
                                 (None, "unavailable", None))

    def test_overdue_settlement_lacks_a_new_deadline_forecast(self):
        b = bundle(counts=(None, 2))
        outcome = b.success_outcomes[0]
        expired = replace(outcome, report=replace(outcome.report, settles_on=DAY - timedelta(days=1)))
        c = calculate_case(replace(b, success_outcomes=(expired, b.success_outcomes[1])))
        slack = next(m for m in c.placements[0].additional_metrics if m.name == "expected_report_slack")
        self.assertEqual((slack.status, slack.value, slack.inputs["fits_deadline"]), ("pending", None, None))

    def test_equal_spend_difference_includes_confirmed_zero_arm(self):
        b = bundle(counts=(0, 4), spend=("20", "20"), question="Compare outcomes at equal spend.")
        original = b.comparisons[0].arms[0].members
        comparison = CompletedComparison("trial", (ComparisonArm("first_arm", (original[0],)),
                                                     ComparisonArm("second_arm", (original[1],))))
        c = calculate_case(replace(b, comparisons=(comparison,)))
        difference = next(m for m in c.case_calculations if m.name == "equal_spend_qualifying_outcome_difference")
        self.assertEqual(difference.value, 4)
        self.assertTrue({"first_arm", "second_arm", "count-first", "count-second"} <= set(difference.source_ids))

    def test_retained_value_deductions_and_measured_loss(self):
        b = bundle(counts=(3, 0), objective="net_value", incentive_cost_usd="0.70", outcome_value_usd="5.10",
                   definitions=("Returns were removed from the retained total.", None))
        a, zero = (PerformanceEngine(b).cohort([k]) for k in ("first", "second"))
        self.assertEqual(a.primary.value, 2.95)
        self.assertEqual(zero.primary.value, -29.75)
        self.assertEqual(a.primary.inputs["deliveries"][0]["incentive_usd"], "0.70")

    def test_signed_contribution_is_ad_specific_dated_and_already_net(self):
        question = ("Signed contribution terms published and effective on 2026-08-09 are $7.50 per qualifying unit "
                    "for variant and $8 for another. Signed contribution terms published and effective on "
                    "2026-08-11 are $20 for variant. These amounts already reflect returns and offer credits.")
        b = bundle(question=question, objective="net_value", incentive_cost_usd="1.25", outcome_value_usd="30")
        self.assertEqual(historical_terms(b.request, "variant").margin, Decimal("7.50"))
        self.assertIsNone(historical_terms(b.request, "unknown"))
        self.assertEqual(PerformanceEngine(b).cohort(["first"]).primary.value, 12.25)
        conflict = b.request.model_copy(update={"question": question + " Signed contribution terms published and "
                                                "effective on 2026-08-09 are $9 for variant."})
        self.assertIsNone(historical_terms(conflict, "variant"))

    def test_signed_booking_rounds_units_before_incentive_and_spend(self):
        b = bundle(objective="net_value", incentive_cost_usd="0.75", spend=("10", "20"))
        limit = AdLimit("signed-quote", "market", "variant", Decimal("29"), None, DAY, DAY,
                        "Signed account finance terms for this full $29 booking. Contribution is $5.25 per "
                        "qualifying order, after merchandise and fulfillment costs and before the per-order incentive.")
        c = PerformanceEngine(b).cohort(["first"])
        metrics = booking_metrics(c, booking(b.request, limit), b.request.objective)
        self.assertEqual([m.value for m in metrics], [8, 7, 7])
        self.assertTrue(all(m.status == "projected" and "signed-quote" in m.source_ids for m in metrics))
        self.assertIsNone(booking(b.request, replace(limit, effective_on=DAY + timedelta(days=1))))
        self.assertIsNone(booking(b.request, replace(limit, max_spend_usd=Decimal("30"))))

    def test_signed_volume_quote_preserves_currency_for_cost_objective(self):
        b = bundle()
        first, second = b.client_deliveries
        second = replace(second, ad_id="other")
        limit = AdLimit("quote", "market", first.ad_id, Decimal("20"), None, DAY, DAY,
                        "Signed indivisible booking for the next flight: $20 total, one market and ad.")
        c = calculate_case(replace(b, client_deliveries=(first, second), ad_limits=(limit,)))
        row = c.placements[0]
        self.assertEqual((row.primary.unit, row.primary.status), ("USD", "confirmed"))
        projected = {m.name: m.value for m in row.additional_metrics if m.status == "projected"}
        self.assertEqual(projected, {"projected_qualifying_outcomes": 5, "projected_cost_per_outcome": 4})

    def test_unresolved_outcome_and_cost_bounds(self):
        n, cost = unresolved_outcomes(8, 3, Decimal("55"), ["roster"], {"source": "signed roster"})
        self.assertEqual((n.value, n.status, n.lower_bound, n.upper_bound), (None, "pending", 8, 11))
        self.assertEqual((cost.lower_bound, cost.upper_bound), (5, 6.875))
        n, cost = unresolved_outcomes(0, None, Decimal("20"), ["roster"], {})
        self.assertIsNone(n.upper_bound)
        self.assertIsNone(cost.lower_bound)
        self.assertIsNone(cost.upper_bound)

    def test_break_even_and_additional_adverse_events(self):
        self.assertEqual(break_even_units(Decimal("25.01"), Decimal("5")), 6)
        self.assertIsNone(break_even_units(Decimal("25"), Decimal("0")))
        self.assertEqual(failure_headroom(1, 24, "<=", Decimal("6")), 0)
        self.assertEqual(failure_headroom(48, 50, ">=", Decimal("93.5")), 1)

    def test_deadline_day_zero_ceiling_and_separate_roster_check(self):
        slot = TestSlot("slot", DAY, 17, 16, 8, 2, Decimal("19.50"), "slot-terms")
        m = slot.timeline(DAY + timedelta(days=5), "request")
        self.assertEqual((m.inputs["delivery_days"], m.value, m.inputs["fits_deadline"], m.inputs["fits_roster"]),
                         (3, 0, True, False))
        self.assertEqual(slot.timeline(DAY + timedelta(days=4), "request").value, -1)

    def test_signed_readout_dates_across_year_end(self):
        cutoff = date(2026, 12, 30)
        req = bundle(question="Can the experiment report by January 4?", as_of=cutoff,
                     decision_deadline=date(2027, 1, 3)).request
        quote = AdLimit("quote", "market", "variant", Decimal("40"), None, cutoff, cutoff,
                        "The test slot is January 1. Media is $5 per arm with no setup charge. "
                        "The slot takes 5 unique people per arm, with 5 available per arm and room to "
                        "assign 3 per arm each day. Allow one day after delivery. The start date is day zero.")
        readout, = signed_test_timelines(req, (quote,))
        self.assertEqual(readout.inputs["estimated_result_date"], "2027-01-04")
        self.assertIs(readout.inputs["fits_deadline"], True)
        self.assertEqual(signed_test_timelines(req, (replace(quote, reported_on=cutoff + timedelta(days=1)),)), [])


class ReleasedMetricsTests(unittest.TestCase):
    def test_all_worked_plan_metric_fields(self):
        result = compare_samples(DATASET)
        self.assertEqual(result.discrepancies, [])
        self.assertEqual(result.cases, 37)
        self.assertEqual(result.matched_placements, result.worked_placements)
        self.assertEqual(result.additional_eligible_deliveries, 0)

    def test_bounded_guardrail_crossing_remains_unknown(self):
        store = EvidenceStore(DATASET)
        observed = set()
        for req in store.marketing_requests():
            if "fixed 100-checkout cohort" not in req.question:
                continue
            row, = [r for r in calculate_case(store.for_request(req)).placements if r.secondary.status == "partial_window"]
            self.assertIsNone(row.secondary.value)
            worst = next(m for m in row.additional_metrics if m.name == "worst_case_rate")
            self.assertEqual(worst.value, row.secondary.upper_bound)
            observed.add((row.secondary.meets_limit, worst.inputs["worst_case_meets_limit"]))
        self.assertEqual(observed, {(True, True), (None, False)})

    def test_signed_portfolio_uses_counts_and_separate_market_cap(self):
        store = EvidenceStore(DATASET)
        checked = 0
        for req in store.marketing_requests():
            if "bundle overlaps both standalone" not in req.question:
                continue
            options = calculate_case(store.for_request(req)).case_calculations
            self.assertEqual(len(options), 4)
            for m in options:
                lines = m.inputs["lines"]
                rate = Fraction(100 * sum(l["uninstalls"] for l in lines), sum(l["installs"] for l in lines))
                self.assertEqual(m.value, sum(l["qualifying"] for l in lines))
                self.assertAlmostEqual(m.inputs["projected_secondary_pct"], float(rate))
                self.assertIs(m.inputs["meets_account_limit"], rate <= req.secondary_limit_pct)
            pair = next(m for m in options if m.inputs["option"] == "both standalones")
            checked += 1
            self.assertIs(pair.inputs["meets_market_limits"], False if "in every funded market" in req.question else None)
        self.assertGreater(checked, 0)
