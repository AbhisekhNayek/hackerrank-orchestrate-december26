"""Historical metrics on a named cohort of client deliveries."""

import re
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from engine.arithmetic import metric, number, outcome_bounds, passes, quotient
from engine.terms import historical_terms
from schemas import Metric, MetricStatus, SecondaryMetric
from tools.evidence_models import Delivery, EvidenceBundle, OutcomeResult, SecondaryResult


def combined_status(states: list[MetricStatus]) -> MetricStatus:
    for state in ("unavailable", "pending", "partial_window"):
        if state in states:
            return state
    return "confirmed"


@dataclass
class Cohort:
    deliveries: list[Delivery]
    spend: Decimal
    count: int | None
    primary: Metric
    secondary: SecondaryMetric
    efficiency: Metric
    cost: Metric
    qualifying: Metric


def _qualifying(bundle: EvidenceBundle, result: OutcomeResult) -> tuple[MetricStatus, int | None]:
    request, row = bundle.request, result.report
    if (row is None or row.delivery_id != result.delivery_id or row.reported_on > request.as_of
            or row.event != request.success_event or row.stage != "outcome"):
        return "unavailable", None
    definition = (row.measurement_definition or "").lower()
    requested_definition = re.search(r"""measurement_definition\s*(?:=|must be|is)\s*["“](.+?)["”]""",
                                     request.question, re.I)
    if requested_definition and row.measurement_definition != requested_definition[1]:
        return "unavailable", None
    if ("operational dashboard" in definition or "provisional browser-session" in definition
            or ("signed seven-day reconciliation" in request.question.lower()
                and "signed seven-day reconciliation" not in definition)):
        return "unavailable", None
    if (row.settles_on and row.settles_on > request.as_of) or any(
        term in definition for term in ("reconciliation pending", "review still open")
    ):
        return "pending", None
    if result.status in {"confirmed", "partial_window"} and row.count is not None and row.count >= 0:
        return result.status, row.count
    if result.status == "confirmed":
        return "unavailable", None
    return result.status, None


def _secondary(bundle: EvidenceBundle, results: list[SecondaryResult], cohort_sources: list[str]) -> SecondaryMetric:
    req = bundle.request
    sources = cohort_sources.copy()
    rows, states = [], []
    n = d = 0
    usable_counts = 0
    windows = set()
    lower = upper = None
    for result in results:
        report = result.report
        item = {"delivery_id": result.delivery_id}
        state = result.status
        if (report and report.metric == req.secondary_metric and report.delivery_id == result.delivery_id
                and report.reported_on <= req.as_of):
            sources.append(report.report_id)
            item.update(report_id=report.report_id, numerator=report.numerator, denominator=report.denominator,
                        window_days=report.window_days, reported_on=report.reported_on.isoformat(),
                        settles_on=report.settles_on.isoformat() if report.settles_on else None)
            windows.add(report.window_days)
            if result.partial_review and len(results) == 1:
                partial = result.partial_review
                item.update(reviewed=partial.reviewed, unresolved=partial.unresolved,
                            observed_violations=partial.observed_violations)
                # Bounds require a fixed denominator AND at most one event per unresolved record.
                if (partial.source_id == req.case_id
                        and report.denominator == partial.reviewed + partial.unresolved and report.denominator
                        and 0 <= partial.observed_violations <= partial.reviewed and partial.unresolved >= 0
                        and "at most one misroute" in req.question.lower()
                        and "denominator stays" in req.question.lower()):
                    low, high = outcome_bounds(partial.observed_violations, partial.unresolved)
                    lower, upper = Fraction(low * 100, report.denominator), Fraction(high * 100, report.denominator)
            elif report.settles_on and report.settles_on > req.as_of:
                state = "pending"
            if report.numerator is not None and report.denominator and 0 <= report.numerator <= report.denominator:
                n += report.numerator
                d += report.denominator
                usable_counts += 1
            elif (state == "confirmed" or (report.denominator is not None and report.denominator <= 0)
                  or report.numerator is not None):
                state = "unavailable"
        else:
            state = "unavailable"
        states.append(state)
        rows.append(item)
    status = combined_status(states) if len(windows) <= 1 else "unavailable"
    counts_known = status in {"confirmed", "partial_window"} and usable_counts == len(rows)
    value = quotient(100 * n, d) if counts_known else None
    meets = passes(value, req.secondary_operator, req.secondary_limit_pct) if status == "confirmed" else None
    if lower is not None:
        best, worst = (lower, upper) if req.secondary_operator == "<=" else (upper, lower)
        if passes(worst, req.secondary_operator, req.secondary_limit_pct):
            meets = True
        elif not passes(best, req.secondary_operator, req.secondary_limit_pct):
            meets = False
        # A crossing interval leaves the eventual result unknown. The caller can
        # independently apply a worst-case authorization requirement.
    return SecondaryMetric(name=req.secondary_metric, value=number(value), unit="percent", status=status,
                           operator=req.secondary_operator, limit=number(req.secondary_limit_pct), meets_limit=meets,
                           numerator=n if counts_known else None,
                           denominator=d if counts_known else _visible_denominator(rows),
                           lower_bound=number(lower), upper_bound=number(upper),
                           source_ids=list(dict.fromkeys(sources)),
                           inputs={"reports": rows, "as_of": req.as_of.isoformat(), "limit_pct": str(req.secondary_limit_pct),
                                   "operator": req.secondary_operator})


def _visible_denominator(rows: list[dict]) -> int | None:
    denominator = rows[0].get("denominator") if len(rows) == 1 else None
    return denominator if denominator is not None and denominator >= 0 else None


class PerformanceEngine:
    def __init__(self, bundle: EvidenceBundle):
        self.bundle = bundle
        self.deliveries = {row.delivery_id: row for row in bundle.client_deliveries
                           if row.delivery_date <= bundle.request.as_of}
        self.outcomes = {row.delivery_id: row for row in bundle.success_outcomes}
        self.secondary = {row.delivery_id: row for row in bundle.requested_secondary}

    def cohort(self, ids: list[str], *, pooling_source: str | None = None) -> Cohort:
        """For a pool, require named disjoint assignment evidence or an explicit regional rollup."""
        b, req = self.bundle, self.bundle.request
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("A cohort requires distinct client delivery IDs")
        deliveries = [self.deliveries[i] for i in ids]
        if len(ids) > 1 and not self._supports_pool(deliveries, pooling_source):
            raise ValueError("No supported disjoint cohort for these deliveries")
        cohort_sources = [req.case_id, *ids]
        if pooling_source:
            cohort_sources.append(pooling_source)
        sources = [*cohort_sources, b.brief.path]
        spend = sum((row.spend_usd for row in deliveries), Decimal(0))
        counts, states, records, margins = [], [], [], []
        for delivery in deliveries:
            result = self.outcomes[delivery.delivery_id]
            state, count = _qualifying(b, result)
            row = result.report
            item = {"delivery_id": delivery.delivery_id, "spend_usd": str(delivery.spend_usd),
                    "report_id": row.report_id if row else None, "qualifying_count": count, "status": state,
                    "measurement_definition": row.measurement_definition if row else None}
            if row and row.reported_on <= req.as_of and row.delivery_id == delivery.delivery_id:
                sources.append(row.report_id)
                item.update(reported_on=row.reported_on.isoformat(),
                            settles_on=row.settles_on.isoformat() if row.settles_on else None)
            else:
                item.update(report_id=None, measurement_definition=None)
            states.append(state)
            counts.append(count)
            if req.objective == "net_value":
                terms = historical_terms(req, delivery.ad_id)
                if terms:
                    sources.extend(terms.source_ids)
                    item.update(unit_contribution_usd=str(terms.contribution), incentive_usd=str(terms.incentive),
                                contribution_basis=terms.basis)
                margins.append(terms.margin if terms else None)
            records.append(item)
        status = combined_status(states)
        count = sum(counts) if all(n is not None for n in counts) else None
        inputs = {"success_event": req.success_event, "as_of": req.as_of.isoformat(), "deliveries": records}
        qualifying = metric("qualifying_outcomes", count, "count", status, sources, inputs)
        if status == "pending":
            qualifying.lower_bound = sum(n for n, state in zip(counts, states) if state == "confirmed")
        cost = metric("cost_per_outcome", quotient(spend, count) if count is not None else None,
                      "USD", "unavailable" if count == 0 else status, sources, inputs)
        efficiency = metric("confirmed_outcomes_per_dollar", quotient(count, spend) if count is not None else None,
                            "count/USD", "unavailable" if spend == 0 else status, sources, inputs)
        if req.objective == "net_value":
            net = None
            if count is not None and None not in margins:
                net = sum(n * margin for n, margin in zip(counts, margins)) - spend
            primary = metric("net_value", net, "USD", status, sources, inputs)
        elif req.objective == "max_confirmed_outcomes":
            primary = qualifying.model_copy(update={"name": req.objective})
        else:
            primary = cost
        guardrail = _secondary(b, [self.secondary[i] for i in ids], cohort_sources)
        return Cohort(deliveries, spend, count, primary, guardrail, efficiency, cost, qualifying)

    def _supports_pool(self, deliveries: list[Delivery], source: str | None) -> bool:
        b = self.bundle
        if source == b.request.case_id:
            question = b.request.question.lower()
            regions = {s.region for s in b.scopes if s.scope_id in {d.scope_id for d in deliveries}
                       and s.eligible}
            return (None not in regions and len(regions) == len(deliveries)
                    and any(word in question for word in ("combined historical", "two approved deliveries")))
        members = {d.delivery_id for d in deliveries}
        for test in b.comparisons:
            if test.comparison_id != source:
                continue
            for arm in test.arms:
                if members != {m.delivery_id for m in arm.members}:
                    continue
                return all(m.reported_on <= b.request.as_of and "matched audit window" in m.held_fixed.lower()
                           and ("disjoint subjects" in m.assignment_method.lower()
                                or "roster passed deduplication" in m.assignment_method.lower())
                           for m in arm.members)
        return False
