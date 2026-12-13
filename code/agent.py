"""Public planning entry point for the current CampaignIQ application phase."""

from dataclasses import dataclass

from engine.fallback import deferred_plan
from prompts import REQUEST_INTENT
from providers.base import Generation, Provider
from schemas import CampaignPlan, CampaignRequest, RequestIntent
from tools.evidence import EvidenceStore


@dataclass(frozen=True)
class CaseRun:
    plan: CampaignPlan
    intent: Generation[RequestIntent]
    delivery_ids: tuple[str, ...]


def plan_case(
    request: CampaignRequest,
    evidence: EvidenceStore,
    provider: Provider | None = None,
) -> CaseRun:
    scopes = evidence.case_scopes(request)
    intent: Generation[RequestIntent]
    if provider is None:
        intent = Generation("fallback", reason="offline")
    else:
        intent = provider.generate(REQUEST_INTENT, {"question": request.question})
    plan = deferred_plan(request, scopes)
    return CaseRun(plan, intent, tuple(delivery_id for scope in scopes for delivery_id in scope.delivery_ids))
