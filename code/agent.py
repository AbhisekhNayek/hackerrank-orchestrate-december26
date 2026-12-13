"""Public planning entry point for the current CampaignIQ application phase."""

from dataclasses import dataclass

from engine.allocation import AllocationResult, allocate
from engine.case_metrics import CaseMetrics, calculate_case
from engine.creative import CreativeReview, review_creative
from engine.fallback import build_plan
from prompts import REQUEST_INTENT
from providers.base import Generation, Provider
from schemas import CampaignPlan, CampaignRequest, RequestIntent
from tools.creative_inspection import CreativeInspector
from tools.evidence import EvidenceStore
from tools.evidence_models import EvidenceBundle


@dataclass(frozen=True)
class CaseRun:
    plan: CampaignPlan
    intent: Generation[RequestIntent]
    evidence: EvidenceBundle
    metrics: CaseMetrics
    allocation: AllocationResult
    creative: CreativeReview

    @property
    def delivery_ids(self) -> tuple[str, ...]:
        return tuple(row.delivery_id for row in self.evidence.client_deliveries)


def plan_case(
    request: CampaignRequest,
    evidence: EvidenceStore,
    provider: Provider | None = None,
    *,
    creative_inspector: CreativeInspector | None = None,
) -> CaseRun:
    bundle = evidence.for_request(request)
    intent: Generation[RequestIntent]
    if provider is None:
        intent = Generation("fallback", reason="offline")
    else:
        intent = provider.generate(REQUEST_INTENT, {"question": request.question})
    metrics = calculate_case(bundle)
    allocation = allocate(bundle, metrics)
    creative = review_creative(bundle, allocation, creative_inspector)
    plan = build_plan(request, bundle.scopes, metrics, allocation)
    refs = {(ref.source_id, ref.detail): ref for ref in (*plan.evidence_refs_json, *creative.references)}
    rationale = plan.rationale
    if creative.media_required and not any(item.observation for item in creative.media):
        rationale += " The requested visual or audio details are unavailable."
    plan = plan.model_copy(update={"creative_recommendations_json": creative.recommendations,
                                   "evidence_refs_json": list(refs.values()), "rationale": rationale})
    return CaseRun(plan, intent, bundle, metrics, allocation, creative)
