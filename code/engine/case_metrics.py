"""Calculate delivery, comparison-arm and request-level metrics from one evidence bundle."""

import re
from collections import Counter
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction
from math import floor

from engine.arithmetic import metric, number
from engine.performance import Cohort, PerformanceEngine
from engine.scenarios import booking_metrics, delivery_scenarios, unresolved_outcomes
from engine.signed_forecasts import signed_forecasts
from engine.terms import booking, test_timelines
from schemas import DecisionMetrics, EvidenceRef, Metric, ScopeRef
from tools.evidence_models import EvidenceBundle


@dataclass
class CaseMetrics:
    placements: list[DecisionMetrics]
    case_calculations: list[Metric]
    references: list[EvidenceRef]


def _named(group: Cohort, label: str) -> list[Metric]:
    result = []
    for measurement in (group.primary, group.secondary, group.qualifying, group.efficiency):
        result.append(measurement.model_copy(update={"inputs": {**measurement.inputs, "cohort": label}}))
    return result


def _regional_totals(engine: PerformanceEngine, by_delivery: dict[str, Cohort]) -> list[Metric]:
    b = engine.bundle
    question = b.request.question.lower()
    if not any(s in question for s in ("two approved deliveries", "combined historical")):
        return []
    selected = []
    limits = {(l.scope_id, l.ad_id): l for l in b.ad_limits}
    for scope in b.scopes:
        if not scope.eligible or scope.max_spend_usd == 0:
            continue
        candidates = []
        for delivery_id in scope.delivery_ids:
            if delivery_id not in by_delivery:
                continue
            c = by_delivery[delivery_id]
            d = c.deliveries[0]
            limit = limits.get((scope.scope_id, d.ad_id))
            if limit and (limit.remaining_capacity == 0 or limit.max_spend_usd == 0):
                continue
            if c.count and c.cost.status == "confirmed" and c.secondary.meets_limit is True:
                candidates.append((Fraction(c.spend) / c.count, delivery_id))
        if candidates:
            selected.append(min(candidates)[1])
    if len(selected) < 2:
        return []
    if "two approved deliveries" in question and (len(selected) != 2 or
            len({engine.deliveries[i].ad_id for i in selected}) != 1):
        return []
    try:
        pooled = engine.cohort(selected, pooling_source=b.request.case_id)
    except ValueError:
        return []
    return _named(pooled, "lowest qualifying observed cost in each approved market")


def _arm_results(engine: PerformanceEngine, observed: dict[str, Cohort]) -> list[Metric]:
    b = engine.bundle
    metrics = []
    for test in b.comparisons:
        if any(m.reported_on > b.request.as_of or m.delivery_id not in observed
               for arm in test.arms for m in arm.members):
            continue
        completed, unresolved = [], []
        for arm in test.arms:
            ids = [m.delivery_id for m in arm.members]
            try:
                group = engine.cohort(ids, pooling_source=test.comparison_id)
            except ValueError:
                # Membership alone does not prove unique qualifying people. Keep
                # each delivery visible. Open batches still have known media cost.
                if all(observed[i].qualifying.status == "pending" for i in ids):
                    unresolved.append((arm.arm_id, ids))
                continue
            arm_metrics = _named(group, f"{test.comparison_id}/{arm.arm_id}")
            for measurement in arm_metrics:
                measurement.source_ids = [*measurement.source_ids, arm.arm_id]
            metrics.extend(arm_metrics)
            if group.qualifying.status == "confirmed":
                completed.append((arm.arm_id, group))
            elif group.qualifying.status == "pending":
                unresolved.append((arm.arm_id, ids))
        if len(completed) == 2 and "at equal spend" in b.request.question.lower():
            (arm_a, first), (arm_b, second) = completed
            if first.spend == second.spend:
                metrics.append(metric("equal_spend_qualifying_outcome_difference", second.count - first.count,
                                      "count", "confirmed", [test.comparison_id, arm_a, arm_b, *first.qualifying.source_ids,
                                                             *second.qualifying.source_ids],
                                      {"first_arm": arm_a, "first": first.qualifying.inputs, "second_arm": arm_b,
                                       "second": second.qualifying.inputs, "difference": "second minus first"}))
        for arm_id, ids in unresolved:
            spend = sum(observed[i].spend for i in ids)
            sources = [b.request.case_id, test.comparison_id, arm_id]
            for i in ids:
                sources.extend(observed[i].qualifying.source_ids)
            known = sum(observed[i].count for i in ids if observed[i].qualifying.status == "confirmed")
            inputs = {"arm_id": arm_id, "spend_by_delivery_usd": {i: str(observed[i].spend) for i in ids}}
            metrics.extend(unresolved_outcomes(known, None, spend, sources, inputs))
            provisional = [r for r in b.outcome_reports if r.delivery_id in ids and r.stage == "funnel"
                           and r.reported_on <= b.request.as_of and r.count is not None and
                           "provisional browser-session completions" in
                           (r.measurement_definition or "").lower()]
            if len(provisional) == len(ids) and {r.delivery_id for r in provisional} == set(ids):
                # This is a sensitivity analysis of the listed candidates.
                # The dashboard cannot establish the size of a unique verified roster.
                scenarios = unresolved_outcomes(known, sum(r.count for r in provisional), spend,
                                                [*sources, *(r.report_id for r in provisional)],
                                                {**inputs, "candidate_rows": {r.report_id: r.count for r in provisional},
                                                 "assumption": "only these rows resolve, at most one qualifying unit per row"})
                for scenario in scenarios:
                    scenario.name = "candidate_only_" + scenario.name
                    metrics.append(scenario)
            for other_id, ref in completed:
                if ref.spend > 0 and ref.count > 0 and b.request.objective == "cost_per_outcome":
                    target = Fraction(spend) * ref.count / Fraction(ref.spend)
                    metrics.append(metric("minimum_total_outcomes_to_beat_arm_cost", floor(target) + 1,
                                          "count", "projected", [*sources, other_id, *ref.cost.source_ids],
                                          {**inputs, "reference_arm": other_id, "reference_spend_usd": str(ref.spend),
                                           "reference_qualifying_outcomes": ref.count, "strict_improvement": True}))
    return metrics


def _capped_test_balance(b: EvidenceBundle, observed: dict[str, Cohort]) -> list[Metric]:
    """Conditional test arithmetic when the request fixes the rollout at a signed cap."""
    req = b.request
    price = re.search(r"\$(\d+(?:\.\d+)?)(?: of media for each arm|-per-arm minimum)", req.question)
    if not price or "rollout" not in req.question.lower() or len(b.ad_limits) != 1:
        return []
    limit = b.ad_limits[0]
    if limit.max_spend_usd is None or "rollout clearance" not in limit.reason.lower():
        return []
    scope = next(s for s in b.scopes if s.scope_id == limit.scope_id)
    matches = [c for c in observed.values() if c.deliveries[0].ad_id == limit.ad_id
               and c.deliveries[0].scope_id == limit.scope_id and c.qualifying.status == "confirmed"
               and c.count and c.secondary.meets_limit is True]
    if not scope.eligible or len(matches) != 1 or limit.remaining_capacity is not None:
        return []
    cap = min(v for v in (limit.max_spend_usd, scope.max_spend_usd, req.budget_usd) if v is not None)
    left = req.budget_usd - cap
    per_arm = Decimal(price[1])
    inputs = {"budget_usd": str(req.budget_usd), "conditional_rollout_usd": str(cap),
              "scope_cap_usd": str(scope.max_spend_usd) if scope.max_spend_usd is not None else None,
              "ad_cap_usd": str(limit.max_spend_usd), "available_for_test_usd": str(left),
              "minimum_per_arm_usd": str(per_arm), "arms": 2, "fits_budget": 2 * per_arm <= left}
    sources = [req.case_id, limit.limit_id, scope.scope_id, *matches[0].primary.source_ids,
               *matches[0].secondary.source_ids]
    return [metric("test_budget_surplus", left - 2 * per_arm, "USD", "projected", sources, inputs),
            metric("affordable_per_arm", left / 2, "USD", "projected", sources, inputs)]


def calculate_case(b: EvidenceBundle) -> CaseMetrics:
    engine = PerformanceEngine(b)
    observed, placements = {}, []
    req = b.request
    b = replace(b, ad_limits=tuple(l for l in b.ad_limits if max(l.reported_on, l.effective_on) <= req.as_of))
    limits = {(l.scope_id, l.ad_id): l for l in b.ad_limits}
    delivery_counts = Counter((d.scope_id, d.ad_id) for d in engine.deliveries.values())
    references = {req.case_id: f"Objective {req.objective}. {req.secondary_metric} {req.secondary_operator} "
                               f"{req.secondary_limit_pct}%. Cutoff {req.as_of}.",
                  b.brief.path: f"Campaign qualifying unit for {req.success_event}."}
    for d in engine.deliveries.values():
        c = engine.cohort([d.delivery_id])
        observed[d.delivery_id] = c
        extra = [c.efficiency, *delivery_scenarios(c, b)]
        if req.objective != "cost_per_outcome":
            extra.append(c.cost)
        primary = c.primary
        limit = limits.get((d.scope_id, d.ad_id))
        quote = booking(req, limit) if delivery_counts[d.scope_id, d.ad_id] == 1 else None
        if quote:
            forecasts = booking_metrics(c, quote, req.objective)
            if req.objective == "cost_per_outcome":
                extra.extend(forecasts)
            else:
                projected = forecasts[1] if req.objective == "net_value" else forecasts[0]
                primary = projected.model_copy(update={"name": req.objective})
                extra.extend([c.qualifying, *[m for m in forecasts if m is not projected]])
        placements.append(DecisionMetrics(ad_variant_id=d.ad_id, scope=ScopeRef(scope_id=d.scope_id),
                                          delivery_ids=[d.delivery_id], spend_usd=number(c.spend),
                                          qualifying_outcomes=c.count if c.qualifying.status == "confirmed" else None,
                                          primary=primary, secondary=c.secondary, additional_metrics=extra))
        references[d.delivery_id] = f"{d.ad_id} in {d.scope_id} spent {d.spend_usd} USD on {d.delivery_date}."
    case_calculations = [*_regional_totals(engine, observed), *_arm_results(engine, observed),
                         *test_timelines(req, b.ad_limits), *signed_forecasts(b), *_capped_test_balance(b, observed)]
    # Store each combined or hypothetical calculation once in the CSV, beside
    # a participating placement. Its inputs identify the scope of the result.
    for measurement in case_calculations:
        linked = set(measurement.source_ids)
        for placement in placements:
            key = (placement.scope.scope_id, placement.ad_variant_id)
            limit = limits.get(key)
            if (placement.delivery_ids[0] in linked or (limit and limit.limit_id in linked)
                    or (key[0] in linked and key[1] in linked)):
                placement.additional_metrics.append(measurement)
                break
    used = {source for m in case_calculations for source in m.source_ids}
    for row in placements:
        for m in (row.primary, row.secondary, *row.additional_metrics):
            used.update(m.source_ids)
    for report in b.outcome_reports:
        if report.report_id in used:
            references[report.report_id] = f"{report.delivery_id}: {report.event} count {report.count}, published {report.reported_on}."
    for report in b.secondary_reports:
        if report.report_id in used:
            references[report.report_id] = (f"{report.delivery_id}: {report.metric}, {report.numerator} of "
                                            f"{report.denominator} over {report.window_days} days, published {report.reported_on}.")
    for l in b.ad_limits:
        if l.limit_id in used:
            references[l.limit_id] = l.reason
    for s in b.video_segments:
        if s.segment_report_id in used:
            references[s.segment_report_id] = (f"{s.delivery_id}, {s.segment_start_ms}–{s.segment_end_ms} ms: "
                                               f"{s.cta_clicks} CTA clicks from {s.playbacks_at_start} starts.")
    for m in case_calculations:
        for source in m.source_ids:
            references.setdefault(source, f"Source for {m.name} ({m.inputs.get('cohort', m.inputs.get('option', source))}).")
    return CaseMetrics(placements, case_calculations, [EvidenceRef(source_id=k, detail=v) for k, v in references.items()])
