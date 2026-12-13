import re
import unittest
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from agent import plan_case
from engine.allocation import allocate
from engine.case_metrics import calculate_case
from engine.comparisons import analyze_comparisons
from engine.creative import CreativeReview
from engine.experiments import propose_experiment
from engine.intent import derive_intent
from providers.mock import MockProvider
from tests.test_allocation import fixture
from tests.test_financial_metrics import DATASET, DAY
from tools.csv_io import read_plans
from tools.evidence import EvidenceStore
from tools.evidence_models import ComparisonArm, ComparisonMember, CompletedComparison


def trial(*, changed_cta=False, pending=False, language=False, assignment="randomized eligible audience"):
    b = fixture(counts=(None if pending else 10, 4))
    a, z = b.client_ads
    a = replace(a, ad_copy="See your current product.")
    z = replace(z, ad_copy="తెలుగు శీర్షిక" if language else "Try this new message for your current product.",
                cta="See Details" if changed_cta else a.cta)
    scopes = (replace(b.scopes[0], language="te-IN"),) if language else b.scopes
    members = tuple(ComparisonMember("trial", arm, delivery, assignment, "Updated caption", "offer and destination",
                                     DAY) for arm, delivery in (("control", "first"), ("treatment", "second")))
    deliveries = tuple(replace(d, spend_usd=Decimal(20)) for d in b.client_deliveries)
    return replace(b, scopes=scopes, client_ads=(a, z),
                   client_deliveries=deliveries,
                   comparisons=(CompletedComparison("trial", tuple(ComparisonArm(m.arm_id, (m,)) for m in members)),))


def results(bundle):
    allocation = allocate(bundle, calculate_case(bundle))
    return analyze_comparisons(bundle, allocation)[0]


class CompletedComparisonTests(unittest.TestCase):
    def test_change_in_cta_and_copy_cannot_credit_one_element(self):
        row, = results(trial(changed_cta=True))
        self.assertEqual(row.interpretation, "combined_treatment")
        self.assertEqual(set(row.varied), {"copy", "CTA"})
        self.assertNotIn("CTA", row.held_fixed)
        self.assertIn("Individual effects remain unresolved", row.finding)
        self.assertEqual([r.delivery_ids for r in row.arm_results], [["first"], ["second"]])
        self.assertEqual(row.arm_results[0].primary.value, 2)
        self.assertIn("offer", row.held_fixed)

    def test_unlinked_assignment_and_pending_primary_are_explicit(self):
        row, = results(trial(assignment="An unlinked roster included replay accounts.", pending=True))
        self.assertEqual(row.interpretation, "confounded")
        self.assertIn("unlinked retries", row.finding)
        control = row.arm_results[0]
        self.assertEqual(control.primary.status, "pending")
        self.assertIsNone(control.qualifying_outcomes)
        self.assertEqual(control.secondary.numerator, 0)
        self.assertIn("pending qualifying outcomes", row.finding)

    def test_fixed_telugu_audience_and_copy_mismatch_are_distinct(self):
        row, = results(trial(language=True))
        self.assertEqual(row.interpretation, "isolated_element")
        self.assertEqual(row.varied, ["copy language"])
        self.assertIn("control copy en, audience setting te-IN (copy differs", row.finding)
        self.assertIn("treatment copy te, audience setting te-IN", row.finding)
        changed, = results(trial(language=True, changed_cta=True))
        self.assertEqual(changed.interpretation, "combined_treatment")

    def test_future_comparison_member_cannot_enter_readout(self):
        b = trial()
        test, = b.comparisons
        a, z = test.arms
        late = replace(z.members[0], reported_on=DAY + timedelta(days=1))
        self.assertEqual(results(replace(b, comparisons=(replace(test, arms=(a, replace(z, members=(late,)))),))), [])

    def test_release_pooled_and_replenished_arms(self):
        store = EvidenceStore(DATASET)
        observed = set()
        for q in store.marketing_requests():
            if "reconstruct the opening-line experiment" not in q.question:
                continue
            run = plan_case(q, store)
            row, = [c for c in run.plan.comparisons_json if c.status == "analyzed"]
            multi, = [arm for arm in row.arm_results if len(arm.delivery_ids) > 1]
            self.assertEqual(len(multi.deliveries), len(multi.delivery_ids))
            if multi.secondary is not None:
                self.assertEqual(multi.secondary.denominator, sum(d.secondary.denominator for d in multi.deliveries))
                self.assertEqual(multi.qualifying_outcomes, sum(d.qualifying_outcomes for d in multi.deliveries))
            observed.add((multi.primary is not None, row.interpretation))
        self.assertEqual(observed, {(True, "isolated_element"), (False, "confounded")})


def proposed(bundle):
    spec, _ = derive_intent(bundle.request)
    allocation = allocate(bundle, calculate_case(bundle))
    return propose_experiment(bundle, spec.experiment, allocation, [], CreativeReview()), allocation


class ExperimentTests(unittest.TestCase):
    def test_fees_leftover_and_shortfall_are_decimal_and_separate_from_spend(self):
        question = ("Reserve $12.51 unallocated. Propose a test that requires at least $5.25 per arm "
                    "plus a one-time $3.11 setup fee.")
        recommendation, allocation = proposed(fixture(question=question))
        p = recommendation.proposal
        self.assertEqual(allocation.unallocated_usd, Decimal("12.51"))
        self.assertEqual(p.estimated_cost_usd, 13.61)
        self.assertEqual(p.funding_shortfall_usd, 1.10)
        self.assertEqual(p.affordable_media_per_arm_usd, 4.70)
        self.assertIs(p.fits_budget, False)
        self.assertNotIn("fits_deadline", p.model_dump(exclude_unset=True))
        self.assertIn("settle", p.decision_rule)
        self.assertIn("<= 5%", p.decision_rule)

    def test_deadline_and_minimum_sample_are_independent(self):
        question = ("Propose a test. It requires at least 25 distinct users per arm and has 24 approved users per arm. "
                    "Start 2026-08-10 with 10 assigned users per arm per day. Allow 2 days after delivery. "
                    "Report by August 15. The test costs $40 total.")
        recommendation, _ = proposed(fixture(question=question))
        p = recommendation.proposal
        self.assertEqual((p.sample_size_per_arm, p.delivery_days, p.reporting_days), (25, 3, 2))
        self.assertEqual(p.estimated_result_date, date(2026, 8, 15))
        self.assertIs(p.fits_deadline, True)
        self.assertIs(p.fits_roster, False)
        self.assertIn("1 additional approved distinct", p.feasibility_note)

    def test_only_settled_zero_can_trigger_conditional_followup(self):
        q = "Recommend a follow-up creative test for ad_a only if the current cohort has a settled count of zero."
        pending, _ = proposed(fixture(question=q, counts=(None, 4)))
        self.assertIsNone(pending.proposal)
        self.assertIn("pending", pending.note)
        settled, allocation = proposed(fixture(question=q, counts=(0, 4)))
        self.assertIn("ad_a", settled.proposal.arms[0])
        self.assertNotIn("ad_a", [a.ad_variant_id for a in allocation.allocations])

    def test_deterministic_intent_does_not_call_gemini_and_respects_denial(self):
        provider = MockProvider(['{"experiment_excerpt":null}'])
        known = fixture(question="Propose a test of the verification message.").request
        intent, _ = derive_intent(known, provider=provider)
        self.assertIsNotNone(intent.experiment)
        denied = known.model_copy(update={"question": "Do not propose a follow-up test. Use the historical test."})
        intent, _ = derive_intent(denied, provider=provider)
        self.assertIsNone(intent.experiment)
        self.assertEqual(provider.calls, 0)

    def test_release_slots_check_every_constraint_and_keep_rollout_unchanged(self):
        store = EvidenceStore(DATASET)
        checks = set()
        for q in store.marketing_requests():
            if not re.search(r"(January 31|December 13|February 25)", q.question):
                continue
            run = plan_case(q, store)
            p, = [c for c in run.plan.comparisons_json if c.status == "proposed"]
            self.assertEqual(Decimal(str(p.available_for_test_usd)), run.allocation.unallocated_usd)
            self.assertIsNotNone(p.estimated_result_date)
            checks.add((p.fits_budget, p.fits_deadline, "distinct users needed" in p.feasibility_note))
        self.assertEqual(checks, {(True, True, False), (False, True, False),
                                  (True, False, False), (True, False, True)})

    def test_all_worked_comparison_presence_ids_and_published_prices_match(self):
        store = EvidenceStore(DATASET, DATASET / "sample_marketing_requests.csv")
        expected = {plan.case_id: plan.comparisons_json for plan in read_plans(DATASET / "sample_output.csv")}
        for r in store.marketing_requests():
            with self.subTest(case=r.case_id):
                actual = plan_case(r, store).plan.comparisons_json
                self.assertEqual([c.status for c in actual], [c.status for c in expected[r.case_id]])
                for a, b in zip(actual, expected[r.case_id]):
                    if b.status == "analyzed":
                        self.assertEqual((a.comparison_id, a.arms), (b.comparison_id, b.arms))
                    else:
                        self.assertEqual((a.estimated_cost_usd, a.available_for_test_usd, a.fits_budget),
                                         (b.estimated_cost_usd, b.available_for_test_usd, b.fits_budget))
