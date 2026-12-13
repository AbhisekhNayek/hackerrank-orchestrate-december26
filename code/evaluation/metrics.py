"""Independent reconstruction of observed metrics and quantitative scenarios."""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from math import ceil, floor, isclose

from schemas import SecondaryMetric


def money(value):
    return Decimal(str(value))


def equal(actual, expected):
    if actual is None or expected is None:
        return actual is expected
    return isclose(float(actual), float(expected), rel_tol=1e-10, abs_tol=1e-9)


def rate(top, bottom):
    return Fraction(top) / Fraction(bottom) if top is not None and bottom else None


def obeys(value, operator, limit):
    return value <= limit if operator == "<=" else value >= limit


def maturity(states):
    return next((state for state in ("unavailable", "pending", "partial_window") if state in states), "confirmed")


def outcome_status(source, row):
    if not row:
        return "unavailable", None
    definition = row["measurement_definition"] or ""
    explicit = re.search(r'measurement_definition\s*(?:=|must be|is)\s*["“](.+?)["”]', source.request.question, re.I)
    if (explicit and explicit[1] != definition
            or re.search(r"operational dashboard|provisional browser-session", definition, re.I)):
        return "unavailable", None
    if (row["settles_on"] and (row["settles_on"] > source.cutoff or row["count"] is None)
            or re.search(r"reconciliation pending|review still open", definition, re.I)):
        return "pending", None
    if row["count"] is None or row["count"] < 0:
        return "unavailable", None
    partial = re.search(r"partial[- ](?:window|export)|incomplete (?:review )?window", definition, re.I)
    return ("partial_window" if partial else "confirmed"), row["count"]


def contribution(source, ad_id):
    req = source.request
    incentive = req.incentive_cost_usd or Decimal(0)
    if "signed contribution" not in source.question:
        return req.outcome_value_usd - incentive if req.outcome_value_usd is not None else None
    values = {}
    for clause in req.question.split(". "):
        match = re.search(r"signed contribution terms published and effective on (\d{4}-\d\d-\d\d)", clause, re.I)
        value = re.search(r"\$(\d+(?:\.\d+)?)(?: per qualifying unit)? for " + re.escape(ad_id) + r"\b", clause)
        if match and value and match[1] <= source.cutoff:
            values.setdefault(match[1], set()).add(Decimal(value[1]))
    latest = values[max(values)] if values else set()
    if len(latest) == 1:
        return next(iter(latest)) - (0 if "already reflect returns and offer credits" in source.question else incentive)
    return None


@dataclass(frozen=True)
class Cohort:
    spend: Decimal
    count: int | None
    state: str
    net: Decimal | None
    outcome_ids: tuple[str, ...]
    confirmed_count: int


@dataclass(frozen=True)
class Guardrail:
    state: str
    numerator: int | None
    denominator: int | None
    value: Fraction | None
    passed: bool | None
    lower: Fraction | None
    upper: Fraction | None
    report_ids: tuple[str, ...]
    observed: int | None = None


def historical(source, deliveries):
    spend = sum((money(source.deliveries[d]["spend_usd"]) for d in deliveries), Decimal(0))
    rows = [source.outcome(d) for d in deliveries]
    observations = [outcome_status(source, row) for row in rows]
    state = maturity({s for s, _ in observations})
    count = sum(n for _, n in observations) if all(n is not None for _, n in observations) else None
    margins = [contribution(source, source.deliveries[d]["ad_id"]) for d in deliveries]
    net = None
    if count is not None and all(m is not None for m in margins):
        net = sum(n * m for (_, n), m in zip(observations, margins)) - spend
    return Cohort(spend, count, state, net, tuple(r["report_id"] for r in rows if r),
                  sum(n for s, n in observations if s == "confirmed"))


def _review(source, row):
    if not row or row["numerator"] is not None or "denominator stays" not in source.question:
        return None
    parsed = re.search(r"fixed (\d+)-checkout cohort:\s*(\d+) have been adjudicated.*?"
                       r"audit handoff records (\d+) misroutes? among the (\d+) adjudicated",
                       source.question, re.S)
    if not parsed or "at most one misroute" not in source.question:
        return None
    den, reviewed, observed, handoff = map(int, parsed.groups())
    candidates = [d for d in source.deliveries if (r := source.guardrail(d))
                  and r["denominator"] == den and r["numerator"] is None]
    if len(candidates) == 1 and row["delivery_id"] == candidates[0] and 0 <= observed <= reviewed == handoff < den:
        return observed, den - reviewed


def guardrail(source, deliveries, metric=None, operator=None, limit=None):
    req = source.request
    metric = metric or req.secondary_metric
    operator = operator or req.secondary_operator
    limit = Fraction(req.secondary_limit_pct if limit is None else money(limit))
    rows = [source.guardrail(d, metric) for d in deliveries]
    reports = tuple(r["report_id"] for r in rows if r)
    if len(rows) == 1 and metric == req.secondary_metric and (review := _review(source, rows[0])):
        n, unresolved = review
        d = rows[0]["denominator"]
        lo, hi = Fraction(n * 100, d), Fraction((n + unresolved) * 100, d)
        possible = {obeys(v, operator, limit) for v in (lo, hi)}
        return Guardrail("partial_window", None, d, None, possible.pop() if len(possible) == 1 else None,
                         lo, hi, reports, n)
    states = []
    counts = []
    for r in rows:
        if r is None:
            states.append("unavailable")
            continue
        n, d = r["numerator"], r["denominator"]
        valid_counts = n is not None and d and 0 <= n <= d
        pending = r["settles_on"] and (n is None or r["settles_on"] > source.cutoff)
        if pending and (d is None or d > 0) and (n is None or valid_counts):
            states.append("pending")
        elif not valid_counts:
            states.append("unavailable")
        else:
            counts.append((n, d))
            states.append("partial_window" if metric.startswith("seven_day_") and r["window_days"] < 7 else "confirmed")
    state = maturity(states) if len({r["window_days"] for r in rows if r}) <= 1 else "unavailable"
    known = state in {"partial_window", "confirmed"} and len(counts) == len(rows)
    n = sum(c[0] for c in counts) if known else None
    d = sum(c[1] for c in counts) if known else (rows[0]["denominator"] if len(rows) == 1 and rows[0] else None)
    value = rate(n * 100, d) if n is not None else None
    passed = obeys(value, operator, limit) if state == "confirmed" else None
    return Guardrail(state, n, d, value, passed, None, None, reports)


def primary_value(metric, h):
    values = {"qualifying_outcomes": h.count, "max_confirmed_outcomes": h.count,
              "cost_per_outcome": rate(h.spend, h.count), "net_value": h.net,
              "confirmed_outcomes_per_dollar": rate(h.count, h.spend)}
    expected = values[metric]
    return expected, "unavailable" if expected is None and h.state == "confirmed" else h.state


def check_primary(finding, metric, h):
    expected, state = primary_value(metric.name, h)
    if not equal(metric.value, expected) or metric.status != state:
        finding("primary_arithmetic", f"{metric.name} should be {expected} ({state}), found {metric.value} ({metric.status}).",
                *h.outcome_ids)
    if metric.source_ids and not set(h.outcome_ids).issubset(metric.source_ids):
        finding("metric_snapshot", "Primary sources omit the applicable qualifying snapshot.", *h.outcome_ids)


def check_guardrail(finding, metric, result, name, operator, limit):
    if (metric.name != name or metric.operator != operator or not equal(metric.limit, limit)
            or metric.status != result.state or not equal(metric.value, result.value)
            or metric.meets_limit != result.passed or metric.numerator != result.numerator
            or metric.denominator != result.denominator
            or not equal(metric.lower_bound, result.lower) or not equal(metric.upper_bound, result.upper)):
        finding("secondary_arithmetic", f"{name} should be {result.value} ({result.state}), "
                f"counts {result.numerator}/{result.denominator}, limit result {result.passed}.", *result.report_ids)
    if metric.source_ids and not set(result.report_ids).issubset(metric.source_ids):
        finding("metric_snapshot", "Secondary sources omit the applicable guardrail snapshot.", *result.report_ids)


def booking_price(limit):
    if limit:
        match = re.search(r"Signed (?:indivisible booking for the next flight:|account finance terms for this full)"
                          r" \$(\d+(?:\.\d+)?) (?:total|booking)", limit["reason"])
        if match:
            return Decimal(match[1])


def _bound(value, low, high):
    return equal(value.lower_bound, low) and equal(value.upper_bound, high)


def check_scenario(audit, metric, ids):
    """Quantities are taken from release records and question text, never metric inputs."""
    source, req = audit.source, audit.source.request
    name = metric.name
    historical_names = {"qualifying_outcomes", "max_confirmed_outcomes", "cost_per_outcome",
                        "net_value", "confirmed_outcomes_per_dollar"}
    linked = tuple(sorted({s for s in metric.source_ids if s in source.deliveries}))
    ids = linked or tuple(ids)
    if isinstance(metric, SecondaryMetric) and ids:
        operator, limit = (req.secondary_operator, req.secondary_limit_pct) if name == req.secondary_metric else ("<=", 0)
        result = guardrail(source, ids, name, operator, limit)
        check_guardrail(audit.fail, metric, result, name, operator, limit)
        return
    if name in {"equal_spend_qualifying_outcome_difference", "minimum_total_outcomes_to_beat_arm_cost"}:
        comparison = next((source.comparisons[i] for i in metric.source_ids if i in source.comparisons), {})
        arms = {arm: historical(source, [r["delivery_id"] for r in members]) for arm, members in comparison.items()}
        if name == "equal_spend_qualifying_outcome_difference":
            first, second = sorted(arms) if len(arms) == 2 else (None, None)
        else:
            first, second = metric.inputs.get("reference_arm"), metric.inputs.get("arm_id")
        a, b = arms.get(first), arms.get(second)
        expected = None
        if a and b and a.state == "confirmed" and a.spend and a.count is not None:
            if name == "equal_spend_qualifying_outcome_difference" and a.spend == b.spend and b.state == "confirmed":
                expected = b.count - a.count
            elif name == "minimum_total_outcomes_to_beat_arm_cost" and a.count > 0 and first != second:
                expected = floor(Fraction(b.spend) * a.count / Fraction(a.spend)) + 1
        if expected is None or not equal(metric.value, expected):
            audit.fail("scenario_arithmetic", f"Reconstructed arm comparison gives {expected} for {name}.", *metric.source_ids)
        return
    if not ids:
        return
    h = historical(source, ids)
    if name in historical_names and metric.status != "projected":
        check_primary(audit.fail, metric, h)
        return
    d = source.deliveries[ids[0]]
    cap = source.limit(d["ad_id"], d["scope_id"])
    secondary = guardrail(source, ids)
    n, den = secondary.numerator, secondary.denominator
    if n is None:
        n = secondary.observed
    observed_rate = rate(n * 100, den) if n is not None else None
    threshold = Fraction(req.secondary_limit_pct)
    upper_guard = req.secondary_operator == "<="
    prelimit = (floor(threshold * den / 100) if upper_guard else ceil(threshold * den / 100)) if den else None
    price = booking_price(cap)
    expected = None
    if name.startswith(("final_", "candidate_only_final_")):
        known, high = h.confirmed_count, None
        if name.startswith("candidate_only_"):
            provisional = []
            for d_id in ids:
                rows = [r for (delivery, _, stage), reports in source.release.outcomes.items()
                        if delivery == d_id and stage == "funnel" for r in reports
                        if r["count"] is not None and "provisional browser-session completions" in
                        (r["measurement_definition"] or "").casefold()]
                r = source.latest(rows, "report_id")
                if r:
                    provisional.append(r)
            if len(provisional) != len(ids) or not {r["report_id"] for r in provisional}.issubset(metric.source_ids):
                audit.fail("scenario_arithmetic", "Conditional bounds lack cutoff-valid provisional cohort rows.", *metric.source_ids)
                return
            high = known + sum(r["count"] for r in provisional)
        low, upper = (known, high) if name.endswith("qualifying_outcomes") else (rate(h.spend, high), rate(h.spend, known))
        if metric.status != "pending" or metric.value is not None or not _bound(metric, low, upper):
            audit.fail("scenario_arithmetic", f"{name} should be pending with bounds {low} to {upper}.", *metric.source_ids)
        return
    if name == "worst_case_rate":
        expected = secondary.upper
    elif name == "maximum_total_failures":
        expected = prelimit
    elif name == "margin_to_limit" and observed_rate is not None:
        expected = (threshold - observed_rate) if upper_guard else (observed_rate - threshold)
    elif name == "additional_tolerable_failures" and prelimit is not None and n is not None:
        expected = max(0, prelimit - n if upper_guard else n - prelimit)
    elif name == "one_additional_failure_rate" and n is not None:
        expected = rate((n + (1 if upper_guard else -1)) * 100, den)
    elif name == "attendance_rate" and observed_rate is not None:
        expected = 100 - observed_rate
    elif name == "margin_above_minimum_outcomes":
        minimum = re.search(r"require at least (\d+) confirmed outcomes", source.question)
        if minimum and h.count is not None:
            expected = h.count - int(minimum[1])
    elif name == "outcomes_per_100_usd":
        expected = rate(100 * h.count if h.count is not None else None, h.spend)
    elif name == "order_start_to_delivery_rate":
        r = source.outcome(ids[0], "first_app_order_started", "funnel")
        if r and h.count is not None:
            expected = rate(h.count * 100, r["count"])
    elif name == "cta_clicks_per_100_segment_starts":
        segments = [r for r in source.release.segments[ids[0]] if r["segment_report_id"] in metric.source_ids]
        if len(segments) != 1:
            audit.fail("scenario_arithmetic", "Segment rate lacks one matching playback report.", *metric.source_ids)
            return
        r = segments[0]
        expected = rate(r["cta_clicks"] * 100 if r["cta_clicks"] is not None else None, r["playbacks_at_start"])
    elif name == "expected_report_slack":
        is_primary = metric.inputs.get("metric") == "qualifying_outcomes"
        row = source.outcome(ids[0]) if is_primary else source.guardrail(ids[0])
        if row and row["settles_on"] and row["settles_on"] > source.cutoff:
            expected = (req.decision_deadline - date.fromisoformat(row["settles_on"])).days
    elif name in {"test_budget_surplus", "affordable_per_arm"} and cap:
        prices = re.findall(r"\$(\d+(?:\.\d+)?)(?: of media for each arm|-per-arm minimum)", source.question)
        if prices and cap["max_spend_usd"] is not None:
            scope_cap = source.release.scopes[d["scope_id"]]["max_spend_usd"]
            balance = req.budget_usd - min(money(v) for v in (req.budget_usd, scope_cap, cap["max_spend_usd"]) if v is not None)
            expected = balance / 2 if name == "affordable_per_arm" else balance - 2 * Decimal(prices[0])
    elif name == "net_value_per_dollar":
        expected = rate(h.net, h.spend)
    elif name == "net_value_after_one_reversal" and h.net is not None:
        expected = h.net - contribution(source, d["ad_id"])
    elif name in {"projected_qualifying_outcomes", "projected_cost_per_outcome", "projected_net_value",
                  "break_even_qualifying_outcomes"} or name in historical_names and metric.status == "projected":
        quoted = price is not None and cap["limit_id"] in metric.source_ids
        spend = price if quoted else h.spend
        margin = contribution(source, d["ad_id"])
        if quoted and (signed := re.search(r"Contribution is \$(\d+(?:\.\d+)?) per qualifying order", cap["reason"])):
            margin = Decimal(signed[1]) - (req.incentive_cost_usd or 0)
        if name == "break_even_qualifying_outcomes":
            expected = ceil(Fraction(spend) / Fraction(margin)) if margin and margin > 0 else None
        elif quoted and h.state == "confirmed" and h.count is not None and h.spend:
            count = floor(Fraction(price) * h.count / Fraction(h.spend))
            net = count * margin - price if margin is not None else None
            expected = {"projected_qualifying_outcomes": count, "max_confirmed_outcomes": count,
                        "projected_cost_per_outcome": rate(price, count), "cost_per_outcome": rate(price, count),
                        "projected_net_value": net, "net_value": net}.get(name)
    else:
        return
    if not equal(metric.value, expected):
        audit.fail("scenario_arithmetic", f"{name} should be {expected}, found {metric.value}.", *metric.source_ids)
