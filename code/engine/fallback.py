from engine.allocation import AllocationResult
from engine.case_metrics import CaseMetrics
from schemas import CampaignPlan, CampaignRequest, EvidenceRef
from tools.evidence_models import CaseScope


def build_plan(request: CampaignRequest, scopes: tuple[CaseScope, ...], metrics: CaseMetrics,
               result: AllocationResult) -> CampaignPlan:
    references = {ref.source_id: ref for ref in (*metrics.references, *result.references)}
    for scope in scopes:
        eligibility = "eligible" if scope.eligible else "ineligible"
        references[scope.scope_id] = EvidenceRef(
            source_id=scope.scope_id,
            detail=f"Marked {eligibility}. {len(scope.delivery_ids)} client deliveries by {request.as_of}.",
        )
    return CampaignPlan(
        case_id=request.case_id,
        allocations_json=result.allocations,
        unallocated_budget_usd=float(result.unallocated_usd),
        decision_metrics_json=metrics.placements,
        creative_recommendations_json=[],
        comparisons_json=[],
        evidence_refs_json=list(references.values()),
        rationale=result.rationale,
    )
