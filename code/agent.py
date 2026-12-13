"""Public planning entry point for the current CampaignIQ application phase."""

from dataclasses import dataclass

from engine.allocation import AllocationResult, allocate
from engine.case_metrics import CaseMetrics, calculate_case
from engine.comparisons import analyze_comparisons
from engine.creative import CreativeReview, review_creative
from engine.experiments import propose_experiment
from engine.fallback import build_plan
from engine.intent import IntentHint, IntentSpec, derive_intent
from providers.base import Generation, Provider
from schemas import CampaignPlan, CampaignRequest
from tools.creative_inspection import CreativeInspector
from tools.evidence import EvidenceStore
from tools.evidence_models import EvidenceBundle


@dataclass(frozen=True)
class CaseRun:
    plan: CampaignPlan
    intent: Generation[IntentHint]
    intent_spec: IntentSpec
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
    has_test_quote = any("the start date is day zero" in limit.reason.casefold() for limit in bundle.ad_limits)
    intent_spec, intent = derive_intent(request, has_completed=bool(bundle.comparisons), has_test_quote=has_test_quote,
                                        provider=provider)
    metrics = calculate_case(bundle)
    allocation = allocate(bundle, metrics)
    creative = review_creative(bundle, allocation, creative_inspector)
    analyzed, comparison_refs = analyze_comparisons(bundle, allocation)
    experiment = propose_experiment(bundle, intent_spec.experiment, allocation, analyzed, creative)
    comparisons = [*analyzed, *([experiment.proposal] if experiment.proposal else [])]
    plan = build_plan(request, bundle.scopes, metrics, allocation)
    refs = {(ref.source_id, ref.detail): ref for ref in
            (*plan.evidence_refs_json, *creative.references, *comparison_refs, *experiment.references)}
    rationale = plan.rationale
    if experiment.note:
        rationale += " " + experiment.note
    if creative.media_required and not any(item.observation for item in creative.media):
        rationale += " The requested visual or audio details are unavailable."
    plan = plan.model_copy(update={"creative_recommendations_json": creative.recommendations,
                                   "comparisons_json": comparisons,
                                   "evidence_refs_json": list(refs.values()), "rationale": rationale})
    return CaseRun(plan, intent, intent_spec, bundle, metrics, allocation, creative)
