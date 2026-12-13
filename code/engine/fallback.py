from engine.case_metrics import CaseMetrics
from schemas import CampaignPlan, CampaignRequest, EvidenceRef
from tools.evidence_models import CaseScope


def deferred_plan(request: CampaignRequest, scopes: tuple[CaseScope, ...], metrics: CaseMetrics) -> CampaignPlan:
    references = {ref.source_id: ref for ref in metrics.references}
    for scope in scopes:
        eligibility = "eligible" if scope.eligible else "ineligible"
        references[scope.scope_id] = EvidenceRef(
            source_id=scope.scope_id,
            detail=f"Marked {eligibility}. {len(scope.delivery_ids)} client deliveries by {request.as_of}.",
        )
    budget = request.budget_usd
    return CampaignPlan(
        case_id=request.case_id,
        allocations_json=[],
        unallocated_budget_usd=int(budget) if budget == budget.to_integral_value() else float(budget),
        decision_metrics_json=metrics.placements,
        creative_recommendations_json=[],
        comparisons_json=[],
        evidence_refs_json=list(references.values()),
        rationale=("The financial review reports delivery metrics and applicable forecasts. "
                   "The full budget remains available for the booking decision."),
    )
