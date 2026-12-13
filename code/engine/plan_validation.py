"""Validate the final payload against the request and its retrieved records."""

from collections import Counter
from decimal import Decimal
from pathlib import Path

from engine.allocation import AllocationResult
from evaluation.contract import check_contract
from schemas import AnalyzedComparison, CampaignPlan, CampaignRequest, DecisionMetrics
from tools.evidence_models import EvidenceBundle


class PlanError(ValueError):
    pass


def source_index(bundle: EvidenceBundle, dataset: Path) -> dict[str, str]:
    sources = {
        bundle.request.case_id: "Marketing request, objective, evidence cutoff and authorization terms.",
        bundle.brief.campaign_id: f"Campaign brief {bundle.brief.path}.",
        bundle.brief.path: f"Campaign brief for {bundle.brief.campaign_id}.",
    }
    for scope in (*bundle.scopes, *bundle.peer_scopes):
        sources[scope.scope_id] = f"Recorded {scope.region or scope.country} audience and placement scope."
    for ad in (*bundle.client_ads, *bundle.peer_ads):
        sources[ad.ad_id] = f"The catalog records the {ad.ad_source} ad's actual caption, CTA and media."
        for path in ad.media_paths:
            file = (dataset / path).resolve()
            if file.is_relative_to((dataset / "media").resolve()) and file.is_file():
                sources[path] = f"The catalog links this asset to {ad.ad_id}."
    for d in (*bundle.client_deliveries, *bundle.peer_deliveries):
        sources[d.delivery_id] = f"Delivery of {d.ad_id} in {d.scope_id} on {d.delivery_date} for {d.spend_usd} USD."
    for row in bundle.outcome_reports:
        sources[row.report_id] = f"Published {row.event} result for {row.delivery_id} at cutoff."
    for row in bundle.secondary_reports:
        sources[row.report_id] = f"Published {row.metric} cohort for {row.delivery_id} at cutoff."
    for row in bundle.ad_limits:
        sources[row.limit_id] = f"Signed terms for {row.ad_id} in {row.scope_id}. {row.reason}"
    for row in bundle.video_segments:
        sources[row.segment_report_id] = f"{row.delivery_id} playback interval {row.segment_start_ms} to {row.segment_end_ms} ms."
    for test in bundle.comparisons:
        sources[test.comparison_id] = "Recorded experiment assignment and controls."
        for arm in test.arms:
            sources[arm.arm_id] = f"Assignment arm in {test.comparison_id}."
    return sources


def referenced_sources(plan: CampaignPlan) -> set[str]:
    identifiers = {ref.source_id for ref in plan.evidence_refs_json}

    def add_placement(row: DecisionMetrics) -> None:
        identifiers.update((row.ad_variant_id, row.scope.scope_id, *row.delivery_ids))
        for m in (row.primary, row.secondary, *row.additional_metrics):
            identifiers.update(m.source_ids)

    for allocation in plan.allocations_json:
        identifiers.update((allocation.ad_variant_id, allocation.scope.scope_id))
    for row in plan.decision_metrics_json:
        add_placement(row)
    for rec in plan.creative_recommendations_json:
        identifiers.update(item for item in (rec.ad_variant_id, rec.source_id) if item is not None)
    for comparison in plan.comparisons_json:
        if isinstance(comparison, AnalyzedComparison):
            identifiers.update((comparison.comparison_id, *comparison.arms))
            for arm in comparison.arm_results:
                identifiers.update((arm.arm_id, *arm.delivery_ids))
                for metric in (arm.primary, arm.secondary):
                    if metric:
                        identifiers.update(metric.source_ids)
                for delivery in arm.deliveries:
                    add_placement(delivery)
    return identifiers


def validate_plan(plan: CampaignPlan, request: CampaignRequest, sources: set[str]) -> None:
    if errors := check_contract((request,), (plan,)):
        raise PlanError(errors[0])
    if missing := referenced_sources(plan) - sources:
        raise PlanError(f"{request.case_id}: Unknown plan evidence IDs ({', '.join(sorted(missing))})")
    citations = {r.source_id for r in plan.evidence_refs_json}
    if any(rec.source_id is None or rec.source_id not in citations for rec in plan.creative_recommendations_json):
        raise PlanError(f"{request.case_id}: Creative recommendation lacks a source citation")
    for c in plan.comparisons_json:
        if isinstance(c, AnalyzedComparison):
            if c.comparison_id not in citations or c.arms != [arm.arm_id for arm in c.arm_results]:
                raise PlanError(f"{request.case_id}: Completed comparison lacks its source or arm readouts")
        elif c.estimated_cost_usd is not None:
            cost = Decimal(str(c.estimated_cost_usd))
            balance = Decimal(str(plan.unallocated_budget_usd))
            if (Decimal(str(c.available_for_test_usd)) != balance or c.fits_budget != (cost <= balance) or
                    c.funding_shortfall_usd is None or
                    Decimal(str(c.funding_shortfall_usd)) != max(Decimal(0), cost - balance)):
                raise PlanError(f"{request.case_id}: Test cost or funding shortfall does not reconcile")


def validate_decisions(plan: CampaignPlan, bundle: EvidenceBundle, result: AllocationResult) -> None:
    request = bundle.request
    approvals = {(c.scope_id, c.ad_id): c for c in result.candidates}
    scopes = {s.scope_id for s in bundle.scopes if s.case_id == request.case_id and s.eligible}
    ads = {a.ad_id for a in bundle.client_ads if a.ad_source == "campaign" and a.campaign_id == request.campaign_id}
    selected = set()
    by_scope, by_ad = Counter(), Counter()
    for line in plan.allocations_json:
        key = line.scope.scope_id, line.ad_variant_id
        row = approvals.get(key)
        amount = Decimal(str(line.allocation_usd)) * 100
        if (not row or row.reasons or not row.eligible or row.allocation_cents != amount
                or key[0] not in scopes or key[1] not in ads):
            raise PlanError(f"{request.case_id}: Allocation lacks a matching approved candidate")
        selected.add(key)
        by_scope[key[0]] += amount
        by_ad[key[1]] += amount
    if selected != {key for key, row in approvals.items() if row.allocation_cents}:
        raise PlanError(f"{request.case_id}: Allocation rows differ from the selected placements")
    for scope_id, ad_id in selected:
        row = approvals[scope_id, ad_id]
        data = row.inputs
        for consumed, cap in (
            (sum(by_scope.values()), data.get("rollout_budget_cents")),
            (by_scope[scope_id], data.get("scope_cap_cents")),
            (row.allocation_cents, data.get("ad_cap_cents")),
            (row.allocation_cents, data.get("capacity_cap_cents")),
        ):
            if cap is not None and consumed > cap:
                raise PlanError(f"{request.case_id}: Allocation exceeds an evidenced spending cap")
        if any(sum(by_ad[a] for a in g["ad_ids"]) > g["cap_cents"] for g in data.get("applicable_shared_caps", [])):
            raise PlanError(f"{request.case_id}: Allocation exceeds a signed shared cap")
    comparisons = {t.comparison_id: {a.arm_id: [m.delivery_id for m in a.members] for a in t.arms}
                   for t in bundle.comparisons}
    for c in plan.comparisons_json:
        if isinstance(c, AnalyzedComparison):
            if comparisons.get(c.comparison_id) != {a.arm_id: a.delivery_ids for a in c.arm_results}:
                raise PlanError(f"{request.case_id}: Comparison membership differs from the recorded assignment")
