"""Counterfactuals, forecasts, and reporting checks, separate from observed results."""

import re
from decimal import Decimal
from fractions import Fraction
from math import floor

from engine.arithmetic import break_even_units, failure_headroom, metric, number, outcome_bounds, passes, quotient
from engine.performance import Cohort
from engine.terms import Booking, historical_terms
from schemas import Metric, SecondaryMetric
from tools.evidence_models import EvidenceBundle
from tools.report_selection import secondary_status


def unresolved_outcomes(known: int, unresolved: int | None, spend: Decimal, sources: list[str],
                        inputs: dict) -> list[Metric]:
    """Conditional bounds when each unresolved candidate can qualify at most once.

    With no verified candidate roster the upper count and best-case cost are unknown.
    """
    low, high = outcome_bounds(known, unresolved)
    inputs = {**inputs, "already_confirmed": known, "unresolved_candidates": unresolved, "spend_usd": str(spend)}
    count = metric("final_qualifying_outcomes", low if unresolved == 0 else None, "count",
                   "confirmed" if unresolved == 0 else "pending", sources, inputs)
    count.lower_bound, count.upper_bound = low, high
    cost = metric("final_cost_per_outcome", quotient(spend, low) if unresolved == 0 else None,
                  "USD", count.status, sources, inputs)
    cost.lower_bound = number(quotient(spend, high)) if high is not None else None
    cost.upper_bound = number(quotient(spend, low))
    return [count, cost]


def booking_metrics(cohort: Cohort, quote: Booking, objective: str) -> list[Metric]:
    ids = [*cohort.qualifying.source_ids, quote.source_id]
    inputs = {**cohort.qualifying.inputs, "reservation_price_usd": str(quote.price),
              "historical_spend_usd": str(cohort.spend), "historical_qualifying_outcomes": cohort.count,
              "rounding": "floor to whole qualifying outcomes"}
    units = None
    state = cohort.qualifying.status
    if state == "confirmed" and cohort.spend > 0:
        units = floor(Fraction(quote.price) * cohort.count / Fraction(cohort.spend))
        state = "projected"
    forecast = metric("projected_qualifying_outcomes", units, "count", state, ids, inputs)
    if objective != "net_value":
        cost = quotient(quote.price, units) if units is not None else None
        return [forecast, metric("projected_cost_per_outcome", cost, "USD", forecast.status, ids,
                                 {**inputs, "projected_whole_units": units})]
    terms = quote.terms
    net = None
    if terms:
        ids.extend(terms.source_ids)
        inputs = {**inputs, "projected_whole_units": units, "unit_contribution_usd": str(terms.contribution),
                  "incentive_usd_per_unit": str(terms.incentive), "basis": terms.basis}
        if units is not None:
            net = units * terms.margin - quote.price
            inputs["positive_net_value"] = net > 0
    projected_net = metric("projected_net_value", net, "USD", forecast.status if terms else "unavailable", ids, inputs)
    result = [forecast, projected_net]
    if terms:
        result.append(metric("break_even_qualifying_outcomes", break_even_units(quote.price, terms.margin),
                             "count", "projected", ids, inputs))
    return result


def secondary_sensitivity(cohort: Cohort, b: EvidenceBundle) -> list[Metric]:
    req, sec = b.request, cohort.secondary
    operator, limit = req.secondary_operator, req.secondary_limit_pct
    n, d = sec.numerator, sec.denominator
    if sec.lower_bound is not None:
        partial = sec.inputs["reports"][0]
        n = partial["observed_violations"]
        inputs = {**sec.inputs, "fixed_denominator": d, "unresolved": partial["unresolved"]}
        worst = Fraction(100 * (n + partial["unresolved"]), d)
        return [metric("additional_tolerable_failures", failure_headroom(n, d, operator, limit),
                       "count", "partial_window", sec.source_ids, inputs),
                metric("worst_case_rate", worst, "percent", "partial_window", sec.source_ids,
                       {**inputs, "worst_case_meets_limit": passes(worst, operator, limit)})]
    if sec.status != "confirmed":
        return []
    q = req.question.lower()
    value = Fraction(n * 100, d)
    margin = Fraction(limit) - value if operator == "<=" else value - Fraction(limit)
    result = []
    if any(k in q for k in ("percentage-point", "tolerate", "additional return", "failed review",
                            "second substitution", "stress-test")):
        if operator == "<=":
            result.append(metric("maximum_total_failures", floor(Fraction(limit) * d / 100), "count",
                                 "confirmed", sec.source_ids, sec.inputs))
        result.append(metric("margin_to_limit", margin, "percentage points", "confirmed", sec.source_ids, sec.inputs))
        result.append(metric("additional_tolerable_failures", failure_headroom(n, d, operator, limit), "count",
                             "confirmed", sec.source_ids, sec.inputs))
        changed = n + (1 if operator == "<=" else -1)
        if 0 <= changed <= d:
            stress = Fraction(100 * changed, d)
            result.append(metric("one_additional_failure_rate", stress, "percent", "projected", sec.source_ids,
                                 {**sec.inputs, "scenario_numerator": changed, "fixed_denominator": d,
                                  "scenario_meets_limit": passes(stress, operator, limit)}))
    if "attendance rates" in q and "no_show" in sec.name:
        result.append(metric("attendance_rate", 100 - value, "percent", "confirmed", sec.source_ids, sec.inputs))
    return result


def delivery_scenarios(c: Cohort, b: EvidenceBundle) -> list[Metric]:
    req = b.request
    delivery = c.deliveries[0]
    question = req.question.lower()
    result = secondary_sensitivity(c, b)
    minimum = re.search(r"require at least (\d+) confirmed outcomes", question)
    if minimum:
        threshold = int(minimum[1])
        gap = c.count - threshold if c.count is not None else None
        result.append(metric("margin_above_minimum_outcomes", gap, "count", c.qualifying.status,
                             c.qualifying.source_ids, {**c.qualifying.inputs, "required_outcomes": threshold,
                             "meets_minimum": gap >= 0 if c.qualifying.status == "confirmed" else None}))
    if c.qualifying.status == "pending":
        result.extend(unresolved_outcomes(0, None, c.spend, c.qualifying.source_ids, c.qualifying.inputs))
    if c.count is not None and "per $100" in question:
        result.append(metric("outcomes_per_100_usd", quotient(100 * c.count, c.spend), "count/100 USD",
                             c.qualifying.status, c.qualifying.source_ids, c.qualifying.inputs))
    if req.objective == "net_value":
        terms = historical_terms(req, delivery.ad_id)
        if terms and c.count is not None:
            net = c.count * terms.margin - c.spend
            result.append(metric("net_value_per_dollar", quotient(net, c.spend), "USD/USD", c.primary.status,
                                 c.primary.source_ids, c.primary.inputs))
            result.append(metric("break_even_qualifying_outcomes", break_even_units(c.spend, terms.margin),
                                 "count", "projected", c.primary.source_ids, c.primary.inputs))
            if c.count > 0 and "reversed" in question:
                result.append(metric("net_value_after_one_reversal", net - terms.margin, "USD", "projected",
                                     c.primary.source_ids, {**c.primary.inputs, "reversed_units": 1}))
    if "order starts" in question:
        for row in b.outcome_reports:
            if (row.delivery_id == delivery.delivery_id and row.stage == "funnel"
                    and row.reported_on <= req.as_of and row.event == "first_app_order_started"
                    and row.count is not None and c.count is not None):
                result.append(metric("order_start_to_delivery_rate", quotient(100 * c.count, row.count),
                                     "percent", c.qualifying.status, [*c.qualifying.source_ids, row.report_id],
                                     {**c.qualifying.inputs, "order_starts": row.count}))
    if "cta clicks per 100" in question:
        for seg in b.video_segments:
            if seg.delivery_id == delivery.delivery_id and seg.reported_on <= req.as_of:
                value = quotient(100 * seg.cta_clicks, seg.playbacks_at_start) if seg.cta_clicks is not None else None
                result.append(metric("cta_clicks_per_100_segment_starts", value, "clicks/100 playbacks", "confirmed",
                                     [req.case_id, delivery.delivery_id, seg.segment_report_id],
                                     {"start_ms": seg.segment_start_ms, "end_ms": seg.segment_end_ms,
                                      "cta_clicks": seg.cta_clicks, "playbacks_at_start": seg.playbacks_at_start}))
    if "zero live-mode misroutes" in question and req.secondary_metric != "live_mode_misrouting_rate":
        audit = next((r for r in b.secondary_reports if r.delivery_id == delivery.delivery_id and r.reported_on <= req.as_of
                      and r.metric == "live_mode_misrouting_rate"), None)
        state = secondary_status(audit)
        if audit and audit.settles_on and audit.settles_on > req.as_of:
            state = "pending"
        if state == "confirmed" and not 0 <= audit.numerator <= audit.denominator:
            state = "unavailable"
        value = Fraction(100 * audit.numerator, audit.denominator) if state == "confirmed" else None
        result.append(SecondaryMetric(name="live_mode_misrouting_rate", value=number(value), unit="percent",
                                      status=state, limit=0, operator="<=", meets_limit=value == 0 if value is not None else None,
                                      numerator=audit.numerator if audit else None, denominator=audit.denominator if audit else None,
                                      source_ids=[req.case_id, delivery.delivery_id] + ([audit.report_id] if audit else []),
                                      inputs={"numerator": audit.numerator if audit else None,
                                              "denominator": audit.denominator if audit else None, "limit_pct": 0}))
    for observed in (c.qualifying, c.secondary):
        if observed.status == "pending":
            records = b.success_outcomes if observed is c.qualifying else b.requested_secondary
            row = next(r.report for r in records if r.delivery_id == delivery.delivery_id)
            if row and row.reported_on <= req.as_of and row.settles_on and row.delivery_id == delivery.delivery_id:
                days = (req.decision_deadline - row.settles_on).days
                schedule_current = row.settles_on > req.as_of
                result.append(metric("expected_report_slack", days if schedule_current else None, "days",
                                     "projected" if schedule_current else "pending", observed.source_ids,
                                     {"metric": observed.name, "expected_settlement": row.settles_on.isoformat(),
                                      "decision_deadline": req.decision_deadline.isoformat(),
                                      "fits_deadline": days >= 0 if schedule_current else None}))
    return result
