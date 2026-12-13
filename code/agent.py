"""Public planning entry point for the current CampaignIQ application phase."""

from dataclasses import dataclass

from engine.case_metrics import CaseMetrics, calculate_case
from engine.fallback import deferred_plan
from prompts import REQUEST_INTENT
from providers.base import Generation, Provider
from schemas import CampaignPlan, CampaignRequest, RequestIntent
from tools.evidence import EvidenceStore
from tools.evidence_models import EvidenceBundle


@dataclass(frozen=True)
class CaseRun:
    plan: CampaignPlan
    intent: Generation[RequestIntent]
    evidence: EvidenceBundle
    metrics: CaseMetrics

    @property
    def delivery_ids(self) -> tuple[str, ...]:
        return tuple(row.delivery_id for row in self.evidence.client_deliveries)


def plan_case(
    request: CampaignRequest,
    evidence: EvidenceStore,
    provider: Provider | None = None,
) -> CaseRun:
    bundle = evidence.for_request(request)
    intent: Generation[RequestIntent]
    if provider is None:
        intent = Generation("fallback", reason="offline")
    else:
        intent = provider.generate(REQUEST_INTENT, {"question": request.question})
    metrics = calculate_case(bundle)
    plan = deferred_plan(request, bundle.scopes, metrics)
    return CaseRun(plan, intent, bundle, metrics)
