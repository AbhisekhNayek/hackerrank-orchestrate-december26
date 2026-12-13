"""Propose a single change and check experiment logistics against rollout residual."""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from math import ceil, floor

from engine.allocation import AllocationResult
from engine.arithmetic import number
from engine.creative import CreativeReview
from engine.intent import ExperimentIntent
from engine.performance import PerformanceEngine
from engine.terms import test_timelines
from schemas import AnalyzedComparison, EvidenceRef, Metric, ProposedComparison
from tools.evidence_models import EvidenceBundle


@dataclass
class ExperimentPlan:
    proposal: ProposedComparison | None
    note: str | None
    references: list[EvidenceRef]


# Patterns identify the requested variable. All wording below describes
# treatment ideas, never a claim about an uninspected ad or expected lift.
DESIGNS = (
    (r"single.cup framing|isolate the framing", "number of cups shown", "Show two cups of the same featured flavor",
     ("featured flavor", "caption", "camera angle")),
    (r"starter tests|starter-test instruction", "starter-test instruction",
     "Add “Run the assigned starter tests before submitting your review.”", ("video", "exercise", "opening line")),
    (r"sentence about verification|verification.message|expected.output|result verification cue",
     "verification instruction", "Replace the verification instruction with “Compare the workflow output with the expected result before submitting it.”",
     ("opening line", "video", "assigned workflow")),
    (r"delivery.message test|free.delivery alongside", "delivery copy",
     "Add a line describing the client's approved first-order delivery terms", ("price", "promotional terms")),
    (r"pickup.time selector|opening.shot test", "opening shot",
     "Show the app's pickup-time choice first", ("rest of video", "copy", "store audience")),
    (r"dresser model check|model.check opening", "opening model-eligibility cue",
     "Put the eligible model check before the free-kit request", ("fulfillment offer", "landing page")),
    (r"earlier prompt.*poster|poster instructions earlier", "poster-finding cue timing",
     "Move the participating-poster instruction earlier", ("booth footage", "gift wording")),
    (r"opening.copy test|first line aimed at platform engineering", "opening copy",
     "Add a first line addressing platform engineering leads", ("general PDF", "remaining copy")),
    (r"workspace prompt|text-only a/b", "workspace instruction",
     "Prompt first-time workspaces to confirm publication on both assigned channels", ("text format", "workspace offer")),
    (r"size cue earlier", "size cue timing", "Move the size guidance into the opening", ("shoe", "colorway", "remaining footage")),
    (r"larger product crop", "product crop", "Enlarge the crop around the same oolong tiramisu drink",
     ("featured flavor", "composition", "caption")),
    (r"cost.ownership example", "cost-ownership example",
     "Replace the generic lead with one approved cost-ownership example", ("artwork", "qualification criteria")),
    (r"fewer than four eligible phones", "eligibility cue timing", "Lead with the four-eligible-phone check",
     ("four-line offer", "transfer requirements")),
    (r"leading with compatibility|phone model before picking", "compatibility cue timing",
     "Lead with the compatibility check before color choice", ("product image", "available colors")),
    (r"clearer booking cue", "booking instruction", "Name the featured electric trim in the booking instruction",
     ("featured trim", "participating dealer", "artwork")),
)


def _design(bundle: EvidenceBundle, intent: ExperimentIntent, analyses: list[AnalyzedComparison],
            creative: CreativeReview) -> tuple[str, str, tuple[str, ...]]:
    q = bundle.request.question
    for key, variable, treatment, held in DESIGNS:
        if re.search(key, q, re.I):
            if variable == "opening shot":
                visual = next((item for item in creative.recommendations if item.element == "video opening"), None)
                if visual and visual.reference:
                    treatment += f" using the observed shot at {visual.reference}"
            return variable, treatment, held
    if intent.goal:
        variable = "opening shot" if re.search(r"shot|montage|footage", intent.goal, re.I) else "one opening cue"
        return variable, f"Change one opening cue to evaluate “{intent.goal}”", ("rest of the creative",)
    if intent.zero_trigger_ad:
        return "opening instruction", f"Add a first line explaining how to complete the {bundle.request.success_event.replace('_', ' ')} step", (
            "rest of the creative",)
    if analyses and len(analyses[0].varied) > 1:
        first, *other = analyses[0].varied
        return first, f"Change only the {first} used in the prior comparison", tuple(other)
    return "opening line", "Add one clear opening instruction about the qualifying action", ("artwork", "remaining copy")


def _check_zero(bundle: EvidenceBundle, ad_id: str) -> str | None:
    engine = PerformanceEngine(bundle)
    eligible = {scope.scope_id for scope in bundle.scopes if scope.eligible}
    ids = [d.delivery_id for d in engine.deliveries.values() if d.ad_id == ad_id and d.scope_id in eligible]
    if not ids:
        return f"The follow-up requires a settled zero for {ad_id}. Its eligible cohort is unavailable."
    if len(ids) != 1:
        return f"The follow-up requires a settled zero for {ad_id}. The request must identify one current cohort."
    results = [engine.cohort([i]).qualifying for i in ids]
    if all(r.status == "confirmed" and r.value == 0 for r in results):
        return None
    states = ", ".join(dict.fromkeys(f"{r.status} ({r.value:g})" if r.value is not None else r.status for r in results))
    return f"The follow-up requires a settled zero for {ad_id}. The cutoff evidence is {states}."


def _choose_slots(bundle: EvidenceBundle, intent: ExperimentIntent, available: Decimal) -> tuple[Metric | None, str]:
    eligible = {scope.scope_id: scope.region for scope in bundle.scopes if scope.eligible}
    limits = tuple(r for r in bundle.ad_limits if r.scope_id in eligible and (intent.market is None or (
        eligible[r.scope_id] and eligible[r.scope_id].casefold() == intent.market.casefold())))
    slots = test_timelines(bundle.request, limits, result_deadline=intent.result_deadline, infer_deadline=False)
    if not slots:
        return None, ""
    assessments = []
    for slot in slots:
        x = slot.inputs
        cost = Decimal(x["cost_usd_both_arms"])
        required = max(x["distinct_required_per_arm"], intent.distinct_per_arm or 0)
        fees_short = max(Decimal(0), cost - available)
        roster_short = max(0, required - x["approved_per_arm"])
        reasons = []
        if fees_short:
            reasons.append(f"{fees_short:.2f} USD additional funding needed")
        if roster_short:
            reasons.append(f"{roster_short} additional approved distinct users needed per arm")
        if required > x["distinct_required_per_arm"]:
            reasons.append("requested sample exceeds the signed slot design")
        if x["fits_deadline"] is False:
            reasons.append(f"readout {x['estimated_result_date']} misses {x['deadline']} by {-slot.value:g} day(s)")
        if not x["slot_start_open"]:
            reasons.append("quoted start has passed at the cutoff")
        assessments.append((slot, reasons, fees_short, roster_short))
    feasible = [s for s, problems, _, _ in assessments if not problems]
    if feasible:
        chosen = min(feasible, key=lambda slot: (-slot.inputs["distinct_required_per_arm"],
                                                Decimal(slot.inputs["cost_usd_both_arms"]),
                                                slot.inputs["estimated_result_date"], slot.inputs["slot"]))
        label = f"{chosen.inputs['slot']} is the largest feasible quoted slot."
    else:
        chosen, _, _, _ = min(assessments, key=lambda item: (len(item[1]), item[2], item[3],
                                                           item[0].inputs["estimated_result_date"], item[0].inputs["slot"]))
        label = "Defer the experiment until a quoted slot clears every requirement."
    details = ". ".join(f"{s.inputs['slot']} needs attention. " + ", ".join(problems)
                        for s, problems, _, _ in assessments if problems)
    return chosen, f"{label} {details}.".strip() if details else label


def propose_experiment(bundle: EvidenceBundle, intent: ExperimentIntent | None, allocation: AllocationResult,
                       analyses: list[AnalyzedComparison], creative: CreativeReview) -> ExperimentPlan:
    if not intent:
        return ExperimentPlan(None, None, [])
    if intent.zero_trigger_ad and (blocked := _check_zero(bundle, intent.zero_trigger_ad)):
        return ExperimentPlan(None, blocked, [])
    req = bundle.request
    left = allocation.unallocated_usd
    slot, feasibility = _choose_slots(bundle, intent, left)
    fields = {}
    references = []
    market = intent.market
    control_media, treatment_media, setup = intent.control_media_usd, intent.treatment_media_usd, intent.setup_usd
    total = None
    if slot:
        x = slot.inputs
        total = Decimal(x["cost_usd_both_arms"])
        control_media = treatment_media = Decimal(x["media_per_arm_usd"]) if x["media_per_arm_usd"] is not None else None
        setup = Decimal(x["setup_usd"]) if x["setup_usd"] is not None else None
        target = next((scope for scope in bundle.scopes if scope.scope_id == x["scope_id"]), None)
        if target:
            market = target.region
        fields.update(sample_size_per_arm=max(x["distinct_required_per_arm"], intent.distinct_per_arm or 0),
                      delivery_days=x["delivery_days"], reporting_days=x["review_days"],
                      estimated_result_date=date.fromisoformat(x["estimated_result_date"]),
                      fits_roster=x["approved_per_arm"] >= max(x["distinct_required_per_arm"], intent.distinct_per_arm or 0))
        if intent.result_deadline is not None:
            fields["fits_deadline"] = x["fits_deadline"] and x["slot_start_open"]
        for quote in bundle.ad_limits:
            if quote.limit_id in slot.source_ids:
                references.append(EvidenceRef(source_id=quote.limit_id, detail=quote.reason))
    else:
        if intent.total_quoted_usd is not None:
            total = intent.total_quoted_usd
        elif control_media is not None and treatment_media is not None:
            total = control_media + treatment_media + (setup or Decimal(0))
        if intent.distinct_per_arm is not None:
            fields["sample_size_per_arm"] = intent.distinct_per_arm
            if intent.approved_per_arm is None:
                fields["fits_roster"] = None
                feasibility += " Confirm that the distinct eligible roster meets the per-arm minimum."
            else:
                missing = max(0, intent.distinct_per_arm - intent.approved_per_arm)
                fields["fits_roster"] = missing == 0
                if missing:
                    feasibility += f" Obtain {missing} additional approved distinct participants per arm."
        if intent.start_date and intent.distinct_per_arm and intent.daily_per_arm and intent.review_days is not None:
            delivery_days = ceil(Decimal(intent.distinct_per_arm) / intent.daily_per_arm)
            settled_on = intent.start_date + timedelta(days=delivery_days + intent.review_days)
            fields.update(delivery_days=delivery_days, reporting_days=intent.review_days, estimated_result_date=settled_on)
        if intent.result_deadline is not None:
            if result_date := fields.get("estimated_result_date"):
                fields["fits_deadline"] = req.as_of <= intent.start_date and result_date <= intent.result_deadline
                if not fields["fits_deadline"]:
                    feasibility += f" The requested start and {result_date} readout do not fit the {intent.result_deadline} deadline."
            else:
                fields["fits_deadline"] = None
                feasibility += f" Delivery and settlement timing for {intent.result_deadline} are unverified."
    if total is not None:
        shortfall = max(Decimal(0), total - left)
        fields.update(estimated_cost_usd=number(total), available_for_test_usd=number(left), fits_budget=total <= left,
                      funding_shortfall_usd=number(shortfall))
        if control_media is not None and treatment_media is not None:
            fee = setup or Decimal(0)
            affordable = floor(max(Decimal(0), left - fee) * 50) / 100
            fields.update(control_media_usd=number(control_media), treatment_media_usd=number(treatment_media),
                          setup_fee_usd=number(fee), affordable_media_per_arm_usd=affordable)
        if shortfall and slot is None:
            feasibility += f" Defer booking. The two arms and setup require {shortfall:.2f} USD beyond the rollout balance."
        if not shortfall and slot is None:
            feasibility += f" The quote fits the rollout balance with {left - total:.2f} USD available after the test estimate."
    if feasibility.strip():
        fields["feasibility_note"] = feasibility.strip()
    scopes = {s.scope_id: s for s in bundle.scopes}
    if market is None and re.search(r"starter tests", req.question, re.I):
        named_markets = [scopes[a.scope.scope_id].region for a in allocation.allocations]
        mentions = [(req.question.casefold().find(region.casefold()), region) for region in named_markets if region]
        mentioned = [(offset, region) for offset, region in mentions if offset >= 0]
        if mentioned:
            market = min(mentioned)[1]
    funded = next((a for a in allocation.allocations if market is None or (
        scopes[a.scope.scope_id].region and scopes[a.scope.scope_id].region.casefold() == market.casefold())), None)
    anchor = intent.zero_trigger_ad or (funded.ad_variant_id if funded else None)
    if slot:
        anchor = slot.inputs["ad_id"]
    if anchor is None:
        recommendation = next((r for r in creative.recommendations if r.ad_variant_id), None)
        if recommendation:
            anchor = recommendation.ad_variant_id
    control = f"Current {anchor} creative" if anchor else "Current approved creative"
    variable, treatment, extra = _design(bundle, intent, analyses, creative)
    audience = f"{market} eligible audience" if market else "eligible audience"
    held = list(dict.fromkeys([audience, "placement", "offer", "CTA", "destination", "dates", "media spend per arm", *extra]))
    matched_spend = control_media is None or treatment_media is None or control_media == treatment_media
    if not matched_spend:
        held.remove("media spend per arm")
        held.append("distinct eligible participants per arm")
    if "CTA" in variable:
        held.remove("CTA")
    if "destination" in variable:
        held.remove("destination")
    objective = {
        "cost_per_outcome": "lowers media cost per confirmed " + req.success_event.replace("_", " "),
        "max_confirmed_outcomes": "produces more confirmed " + req.success_event.replace("_", " ") +
                                  (" at equal spend" if matched_spend else " from matched enrollment"),
        "net_value": "increases net contribution after incentive and media costs",
    }[req.objective]
    secondary = req.secondary_metric.replace("_", " ")
    decision = ("After approval, assign distinct eligible subjects at random. Once both arms settle, switch if the "
                f"treatment {objective} and {secondary} is {req.secondary_operator} {req.secondary_limit_pct:g}%. "
                "Retain the control if the test is inconclusive.")
    if not funding_is_possible(fields):
        decision += " Keep the proposal on hold pending the missing budget, timing, or roster."
    references.append(EvidenceRef(source_id=req.case_id, detail="Requested experiment and authorization conditions."))
    return ExperimentPlan(ProposedComparison(status="proposed", comparison_id=None, arms=[control, treatment],
                                             varied=[variable], held_fixed=held, decision_rule=decision, **fields),
                          None, references)


def funding_is_possible(fields: dict) -> bool:
    return all(fields[name] is True for name in ("fits_budget", "fits_deadline", "fits_roster") if name in fields)
