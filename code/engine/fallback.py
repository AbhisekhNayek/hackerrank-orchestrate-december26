from schemas import CampaignPlan, CampaignRequest, EvidenceRef
from tools.evidence_models import CaseScope


def deferred_plan(request: CampaignRequest, scopes: tuple[CaseScope, ...]) -> CampaignPlan:
    references = []
    for scope in scopes:
        eligibility = "eligible" if scope.eligible else "ineligible"
        references.append(EvidenceRef(
            source_id=scope.scope_id,
            detail=f"Marked {eligibility}. {len(scope.delivery_ids)} client deliveries by {request.as_of}.",
        ))
    budget = request.budget_usd
    return CampaignPlan(
        case_id=request.case_id,
        allocations_json=[],
        unallocated_budget_usd=int(budget) if budget == budget.to_integral_value() else float(budget),
        decision_metrics_json=[],
        creative_recommendations_json=[],
        comparisons_json=[],
        evidence_refs_json=references,
        rationale=("No rollout is recommended in this application phase. "
                   "The budget remains available until qualifying outcomes, secondary limits, "
                   "and booking constraints have been evaluated."),
    )
