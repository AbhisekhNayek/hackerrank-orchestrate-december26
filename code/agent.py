"""Public planning entry point for the current CampaignIQ application phase."""

from dataclasses import dataclass

from engine.allocation import AllocationResult, allocate
from engine.case_metrics import CaseMetrics, calculate_case
from engine.comparisons import analyze_comparisons
from engine.creative import CreativeReview, add_copy_treatment, review_creative
from engine.experiments import propose_experiment
from engine.fallback import build_plan
from engine.intent import IntentHint, IntentSpec, derive_intent, reconcile_intent
from engine.plan_validation import PlanError, referenced_sources, source_index, validate_decisions, validate_plan
from engine.rationale import explain_plan
from providers.base import Generation, Provider
from schemas import CampaignPlan, CampaignRequest, EvidenceRef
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
    verified_source_ids: tuple[str, ...]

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
    intent_spec, intent = derive_intent(request, provider=provider)
    bundle = evidence.for_request(request)
    has_test_quote = any("the start date is day zero" in limit.reason.casefold() for limit in bundle.ad_limits)
    if bundle.comparisons or has_test_quote:
        intent_spec = reconcile_intent(intent_spec, request, has_completed=bool(bundle.comparisons),
                                       has_test_quote=has_test_quote)
    metrics = calculate_case(bundle)
    allocation = allocate(bundle, metrics)
    creative = review_creative(bundle, allocation, creative_inspector)
    analyzed, comparison_refs = analyze_comparisons(bundle, allocation)
    experiment = propose_experiment(bundle, intent_spec.experiment, allocation, analyzed, creative)
    add_copy_treatment(creative, experiment.proposal, request.question)
    comparisons = [*analyzed, *([experiment.proposal] if experiment.proposal else [])]
    plan = build_plan(request, bundle.scopes, metrics, allocation)
    refs = {(ref.source_id, ref.detail): ref for ref in
            (*plan.evidence_refs_json, *creative.references, *comparison_refs, *experiment.references)}
    rationale, used = explain_plan(bundle, allocation, experiment.proposal, experiment.note,
                                  creative.media_required and not any(i.observation for i in creative.media))
    plan = plan.model_copy(update={"creative_recommendations_json": creative.recommendations,
                                   "comparisons_json": comparisons,
                                   "evidence_refs_json": list(refs.values()), "rationale": rationale})
    known = source_index(bundle, evidence.dataset)
    cited = {ref.source_id for ref in refs.values()}
    additions = (referenced_sources(plan) | used) - cited
    if not additions <= known.keys():
        raise PlanError(f"{request.case_id}: Some calculations or rationale lack retrieved sources")
    plan = plan.model_copy(update={"evidence_refs_json": [
        *refs.values(), *(EvidenceRef(source_id=id, detail=known[id]) for id in sorted(additions)),
    ]})
    plan = CampaignPlan.model_validate_json(plan.model_dump_json(exclude_unset=True))
    validate_plan(plan, request, set(known))
    validate_decisions(plan, bundle, allocation)
    return CaseRun(plan, intent, intent_spec, bundle, metrics, allocation, creative,
                   tuple(sorted(referenced_sources(plan))))
