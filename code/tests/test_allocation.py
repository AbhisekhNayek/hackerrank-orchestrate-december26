from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import product
from random import Random
import unittest

from agent import plan_case
from engine.allocation import allocate
from engine.allocation_solver import Lot, optimize
from engine.case_metrics import calculate_case
from evaluation.worked_metrics import compare_samples
from tests.test_financial_metrics import DATASET, DAY, bundle
from tools.evidence import EvidenceStore
from tools.evidence_models import Ad, AdLimit


def fixture(counts=(10, 4), audit=((0, 20), (1, 20)), *, separate=False, ad_ids=("ad_a", "ad_b"), **fields):
    evidence = bundle(counts=counts, audit=audit, spend=("9", "20"), **fields)
    scope, = evidence.scopes
    deliveries = tuple(replace(d, ad_id=ad) for d, ad in zip(evidence.client_deliveries, ad_ids))
    scopes = (scope,)
    if separate:
        deliveries = (deliveries[0], replace(deliveries[1], scope_id="south"))
        scopes = (replace(scope, delivery_ids=("first",)),
                  replace(scope, scope_id="south", region="South", delivery_ids=("second",)))
    ads = tuple(Ad(ad, evidence.request.campaign_id, "Copy", "Learn More", "", "campaign", "Client") for ad in ad_ids)
    return replace(evidence, client_ads=ads, scopes=scopes, client_deliveries=deliveries, comparisons=())


def plan(evidence):
    result = allocate(evidence, calculate_case(evidence))
    dollars = {(a.scope.scope_id, a.ad_variant_id): Decimal(str(a.allocation_usd)) for a in result.allocations}
    assert sum(dollars.values()) + result.unallocated_usd == evidence.request.budget_usd
    return dollars, result


def reasons(result, ad_id):
    return {r.code for candidate in result.candidates if candidate.ad_id == ad_id for r in candidate.reasons}


class AllocationTests(unittest.TestCase):
    def test_exhaust_budget_and_prefer_the_best_confirmed_rate(self):
        evidence = fixture(budget_usd="9.13")
        amounts, result = plan(evidence)
        self.assertEqual(amounts, {("market", "ad_a"): Decimal("9.13")})
        self.assertEqual(result.unallocated_usd, 0)
        self.assertIn("rollout_budget_exhausted", reasons(result, "ad_b"))

    def test_caps_are_consumed_collectively_and_floor_capacity_to_cents(self):
        evidence = fixture(budget_usd="9.99")
        scope = replace(evidence.scopes[0], max_spend_usd=Decimal("8.75"))
        limit = AdLimit("stock", scope.scope_id, "ad_a", Decimal("4.89"), 4, DAY, DAY, "Local unit inventory")
        amounts, result = plan(replace(evidence, scopes=(scope,), ad_limits=(limit,)))
        self.assertEqual(amounts, {("market", "ad_a"): Decimal("3.60"), ("market", "ad_b"): Decimal("5.15")})
        self.assertEqual(result.unallocated_usd, Decimal("1.24"))
        self.assertEqual(result.candidates[0].inputs["capacity_cap_cents"], 360)

    def test_current_ad_cap_does_not_move_to_other_scope(self):
        evidence = fixture(separate=True, ad_ids=("ad_a", "ad_a"))
        closed = AdLimit("closed", "market", "ad_a", Decimal(0), 0, DAY, DAY, "Closed")
        future = replace(closed, limit_id="future", max_spend_usd=Decimal(80), remaining_capacity=100,
                         effective_on=DAY + timedelta(days=1))
        amounts, result = plan(replace(evidence, ad_limits=(closed, future)))
        self.assertEqual(amounts, {("south", "ad_a"): Decimal(100)})
        self.assertIn("ad_scope_closed", reasons(result, "ad_a"))
        self.assertNotIn("future", result.candidates[0].source_ids)

    def test_scope_and_peer_exclusions(self):
        evidence = fixture(separate=True)
        a, b = evidence.client_ads
        scopes = (replace(evidence.scopes[0], eligible=False), evidence.scopes[1])
        evidence = replace(evidence, client_ads=(a, replace(b, ad_source="peer")), scopes=scopes)
        amounts, result = plan(evidence)
        self.assertEqual(amounts, {})
        self.assertIn("ineligible_scope", reasons(result, "ad_a"))
        self.assertIn("not_client_ad", reasons(result, "ad_b"))

    def test_secondary_failure_pending_and_confirmed_zero(self):
        for a, a_reasons, expected in (((2, 20), "secondary_limit_failed", 10),
                                       ((None, 20), "secondary_pending", None),
                                       ((0, 20), "no_positive_outcome_rate", 0)):
            with self.subTest(secondary=a, outcomes=expected):
                evidence = fixture(counts=(0 if expected == 0 else 10, 4), audit=(a, (1, 20)))
                amounts, result = plan(evidence)
                self.assertEqual(amounts, {("market", "ad_b"): Decimal(100)})
                self.assertIn(a_reasons, reasons(result, "ad_a"))
        _, result = plan(fixture(counts=(None, 4)))
        self.assertIn("outcome_pending", reasons(result, "ad_a"))

    def test_net_value_uses_marginal_terms_and_leaves_negative_spend_open(self):
        question = ("Signed contribution terms published and effective on 2026-08-10 are $0.75 per qualifying "
                    "unit for ad_a and $7 for ad_b. These amounts already reflect returns and offer credits.")
        evidence = fixture(objective="net_value", question=question)
        amounts, result = plan(evidence)
        self.assertEqual(amounts, {("market", "ad_b"): Decimal(100)})
        self.assertIn("nonpositive_net_value", reasons(result, "ad_a"))
        amounts, result = plan(fixture(objective="net_value", outcome_value_usd="0.65"))
        self.assertEqual((amounts, result.unallocated_usd), ({}, Decimal(100)))

    def test_reserve_approved_ids_and_rollout_minimum(self):
        q = "Book only ad_b. Set aside $13.26 for the test. Fund at least $40 on the rollout."
        evidence = fixture(question=q)
        amounts, result = plan(evidence)
        self.assertEqual(amounts, {("market", "ad_b"): Decimal("86.74")})
        self.assertIn("request_restriction", reasons(result, "ad_a"))
        amounts, result = plan(replace(evidence, scopes=(replace(evidence.scopes[0], max_spend_usd=Decimal(35)),)))
        self.assertEqual(amounts, {})
        self.assertEqual(result.unallocated_usd, 100)
        self.assertIn("minimum_rollout_unmet", reasons(result, "ad_b"))

    def test_paid_future_test_price_uses_rollout_balance(self):
        q = "First book the rollout. A useful comparison requires at least $24 of media per arm."
        amounts, _ = plan(fixture(question=q))
        self.assertEqual(amounts, {("market", "ad_a"): Decimal(100)})

    def test_signed_asset_limits_gate_placement(self):
        evidence = fixture()
        limits = tuple(AdLimit("limit_" + a.ad_id, "market", a.ad_id, None, None, DAY, DAY,
                               "Inventory confirmed a caption-only placement. Keep pickup copy and Install Now.")
                       for a in evidence.client_ads)
        ads = (replace(evidence.client_ads[0], media_path="creative.mp4", cta="Install Now", ad_copy="Pickup"),
               replace(evidence.client_ads[1], ad_copy="Schedule pickup", cta="Install Now"))
        amounts, result = plan(replace(evidence, client_ads=ads, ad_limits=limits))
        self.assertEqual(amounts, {("market", "ad_b"): Decimal(100)})
        self.assertIn("placement_incompatible", reasons(result, "ad_a"))

    def test_tied_plans_are_stable(self):
        evidence = fixture(counts=(9, 20))
        expected, _ = plan(evidence)
        reversed_input = replace(evidence, client_deliveries=tuple(reversed(evidence.client_deliveries)))
        self.assertEqual(plan(reversed_input)[0], expected)
        self.assertEqual(expected, {("market", "ad_a"): Decimal(100)})

    def test_whole_booking_maximizes_count_instead_of_rate(self):
        question = "Book at most one complete block at its signed amount. No partial blocks."
        evidence = fixture(objective="max_confirmed_outcomes", question=question)
        quotes = tuple(AdLimit("quote_" + ad, "market", ad, Decimal(price), None, DAY, DAY,
                               "Signed indivisible booking for the next flight: $" + str(price) + " total.")
                       for ad, price in (("ad_a", 9), ("ad_b", 75)))
        self.assertEqual(plan(replace(evidence, ad_limits=quotes))[0], {("market", "ad_b"): Decimal(75)})

    def test_shared_cap_uses_the_latest_visible_decimal_value(self):
        q = ("The shared cap covers ad_a and ad_b together. The shared cap published and effective "
             "on 2026-08-10 is $18.67. The shared cap published and effective on 2026-08-11 is $31.04.")
        evidence = fixture(question=q, separate=True)
        scope = replace(evidence.scopes[0], max_spend_usd=Decimal(5))
        amounts, _ = plan(replace(evidence, scopes=(scope, evidence.scopes[1])))
        self.assertEqual(amounts, {("market", "ad_a"): Decimal(5), ("south", "ad_b"): Decimal("13.67")})

    def test_signed_bound_can_clear_only_with_request_authorization(self):
        store = EvidenceStore(DATASET)
        observations = set()
        for req in store.marketing_requests():
            if "worst-case rate" not in req.question:
                continue
            run = plan_case(req, store)
            partial, = (c for c in run.allocation.candidates if c.inputs.get("secondary_status") == "partial_window")
            observations.add((partial.inputs["meets_secondary_limit"], bool(partial.allocation_cents)))
        self.assertEqual(observations, {(True, True), (None, False)})

    def test_all_worked_sample_allocations(self):
        report = compare_samples(DATASET)
        self.assertEqual(report.allocation_discrepancies, [])
        self.assertEqual(report.matched_allocation_cases, report.cases)
        self.assertEqual(report.matched_allocations, report.worked_allocations)


class SolverTests(unittest.TestCase):
    def test_scope_and_group_intersection_can_force_reallocation(self):
        high, replacement, other = ("one", "a"), ("one", "b"), ("two", "c")
        lots = [Lot(high, 1, Fraction(10)), Lot(replacement, 1, Fraction(8)), Lot(other, 1, Fraction(7))]
        self.assertEqual(optimize(lots, 2, {"one": 1, "two": 1}, {frozenset(("a", "c")): 1}),
                         {replacement: 1, other: 1})
        lots[0] = replace(lots[0], score=Fraction(100))
        caps = {frozenset(("a", "c")): 1}
        self.assertEqual(optimize(lots, 2, {"one": 1, "two": 1}, caps), {high: 1})
        self.assertEqual(optimize(lots, 2, {"one": 1, "two": 1}, caps, minimum=2),
                         {replacement: 1, other: 1})

    def test_overlapping_group_solver_agrees_with_exhaustive_small_instances(self):
        rng = Random(35)
        for _ in range(35):
            lots = [Lot((scope, ad), rng.randrange(3), Fraction(rng.randrange(1, 7), 3))
                    for scope in ("north", "south") for ad in ("a", "b", "c")]
            scopes = {scope: rng.randrange(1, 5) for scope in ("north", "south")}
            groups = {frozenset(("a", "b")): rng.randrange(1, 5), frozenset(("b", "c")): rng.randrange(1, 5)}
            budget, minimum = 5, rng.randrange(3)
            best = Fraction(0)
            for amounts in product(*(range(lot.ceiling + 1) for lot in lots)):
                if not minimum <= sum(amounts) <= budget:
                    continue
                if any(sum(v for lot, v in zip(lots, amounts) if lot.key[0] == scope) > cap
                       for scope, cap in scopes.items()):
                    continue
                if any(sum(v for lot, v in zip(lots, amounts) if lot.key[1] in group) > cap
                       for group, cap in groups.items()):
                    continue
                best = max(best, sum(lot.score * v for lot, v in zip(lots, amounts)))
            solution = optimize(lots, budget, scopes, groups, minimum)
            self.assertEqual(sum(lot.score * solution.get(lot.key, 0) for lot in lots), best)
