"""Describe the validated decision and cite the records behind its material reasons."""

from decimal import Decimal
from fractions import Fraction

from engine.allocation import AllocationResult, Candidate
from engine.diagnostics import explain_diagnostics
from schemas import ProposedComparison
from tools.evidence_models import EvidenceBundle

LOW_PRIORITY = {"rollout_budget_exhausted", "scope_cap_consumed", "shared_cap_consumed", "not_selected"}


def _place(row: Candidate) -> str:
    region = row.inputs.get("scope_region")
    return f"{row.ad_id} in {region} ({row.scope_id})" if region else f"{row.ad_id} in {row.scope_id}"


def _funded_reason(row: Candidate) -> str:
    data = row.inputs
    if "fixed_objective_value" in data:
        detail = f"the whole booking projects {data['projected_units']} qualifying outcomes"
        if "net_per_dollar" in data:
            detail += f" and {float(Fraction(data['fixed_objective_value'])):.2f} USD in net contribution"
        return detail
    if "outcomes_per_dollar" in data:
        count = data["qualifying_outcomes"]
        spend = Decimal(data["historical_spend_usd"])
        detail = f"{count} confirmed qualifying outcomes from {spend:.2f} USD in observed media"
        if "net_per_dollar" in data:
            detail += f", with {float(Fraction(data['net_per_dollar'])):.2f} USD net per additional media dollar at the observed rate"
        if data["secondary_status"] == "partial_window":
            detail += ", with the secondary limit cleared under the request's documented worst-case bound"
        else:
            detail += ", within the secondary limit"
        return detail
    return "the signed portfolio provides the applicable forecast"


def explain_plan(bundle: EvidenceBundle, result: AllocationResult, experiment: ProposedComparison | None,
                 experiment_note: str | None, media_gap: bool) -> tuple[str, set[str]]:
    request = bundle.request
    rows = {(c.scope_id, c.ad_id): c for c in result.candidates}
    sources = {request.case_id}
    sentences = []
    for allocation in result.allocations:
        row = rows[allocation.scope.scope_id, allocation.ad_variant_id]
        sources.update(row.source_ids)
        sentences.append(f"Book {allocation.allocation_usd:.2f} USD for {_place(row)} based on {_funded_reason(row)}.")
    if result.solver == "signed_portfolio_enumeration" and result.allocations:
        spend = {(a.scope.scope_id, a.ad_variant_id): Decimal(str(a.allocation_usd)) for a in result.allocations}
        for option in result.booking_options:
            inputs = option["inputs"]
            if option["reasons"] or spend != {(d["scope_id"], d["ad_id"]): Decimal(d["spend_usd"]) for d in inputs["lines"]}:
                continue
            sources.update(option["source_ids"])
            outcomes = sum(d["qualifying"] for d in inputs["lines"])
            sentences.append(f"The signed booking projects {outcomes} qualifying outcomes and an account "
                             f"secondary rate of {inputs['projected_secondary_pct']:.2f}%.")
            break

    # Surface the closest alternatives by observed intent and explain each
    # distinct material blocker once. The trace carries the full ledger.
    rejected = [c for c in result.candidates if not c.allocation_cents and c.inputs.get("ad_source") == "campaign"]
    rejected.sort(key=lambda c: (
        any(r.code == "ineligible_scope" for r in c.reasons),
        -Fraction(c.inputs.get("qualifying_outcomes") or 0) /
        Fraction(max(Decimal("0.01"), Decimal(c.inputs.get("historical_spend_usd") or 1))),
        c.scope_id, c.ad_id,
    ))
    blockers = set()
    limit = 3
    for row in rejected:
        options = [r for r in row.reasons if r.code not in LOW_PRIORITY and r.code not in blockers]
        if not options:
            continue
        reason = options[0]
        sentences.append(f"Exclude {_place(row)}. {reason.detail}")
        sources.update(row.source_ids)
        blockers.add(reason.code)
        if len(blockers) == limit:
            break
    if not blockers and rejected:
        alternate = rejected[0]
        sources.update(alternate.source_ids)
        if alternate.reasons:
            sentences.append(f"Leave {_place(alternate)} unfunded. {alternate.reasons[0].detail}")
    if not result.allocations and not sentences:
        sentences.append("The cutoff evidence supports no eligible rollout.")
    sentences.append(f"{result.unallocated_usd:.2f} USD remains from the {request.budget_usd:.2f} USD rollout budget.")
    if experiment and experiment.estimated_cost_usd is not None:
        sentences.append(f"The future test estimate is {experiment.estimated_cost_usd:.2f} USD against "
                         f"{result.unallocated_usd:.2f} USD available after rollout.")
        if experiment.feasibility_note:
            sentences.append(experiment.feasibility_note)
    if experiment_note:
        sentences.append(experiment_note)
    diagnostic, refs = explain_diagnostics(bundle)
    if diagnostic:
        sentences.append(diagnostic)
        sources.update(refs)
    if media_gap:
        sentences.append("The requested visual or audio details are unavailable in the inspected evidence.")
    return " ".join(sentences), sources
