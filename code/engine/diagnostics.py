"""Explain request-specific discrepancies using the cutoff-selected release records."""

import re
from datetime import date
from fractions import Fraction

from engine.performance import PerformanceEngine


WINDOW = re.compile(r"Reporting window (\d{4}-\d\d-\d\d) through (\d{4}-\d\d-\d\d)", re.I)
DIMENSIONS = ("country", "region", "audience", "platform", "channel", "device", "os", "language", "age_band")
RATE_EVENTS = {"outbound_click", "engagement_interaction", "landing_engaged_session"}


def _window(report):
    match = WINDOW.search(report.measurement_definition or "")
    if match:
        return tuple(date.fromisoformat(d) for d in match.groups())


def _readout(delivery, report, snapshots, cutoff):
    """Use impressions for impression-based rates and sessions for session-based rates."""
    reports = [report]
    unit, denominator = "impressions", delivery.impressions
    if report.event == "landing_engaged_session":
        session = next((r for r in snapshots if r.event == "landing_page_session"), None)
        unit, denominator = "landing sessions", session.count if session else None
        if session:
            reports.append(session)
    ids = {delivery.delivery_id, delivery.scope_id, delivery.ad_id, *(r.report_id for r in reports)}
    available = all(r.reported_on <= cutoff and (not r.settles_on or r.settles_on <= cutoff) for r in reports)
    definition = report.measurement_definition or ""
    partial = any(re.search(r"partial|incomplete", r.measurement_definition or "", re.I) for r in reports)
    if available and report.count is not None and denominator and denominator > 0:
        pct = Fraction(100 * report.count, denominator)
        label = f"{report.count} {report.event} / {denominator} {unit} ({float(pct):.2f}%)"
    else:
        label = f"{report.event} rate unavailable"
    return f"{delivery.delivery_id} recorded {label}. {definition}", ids, partial


def _benchmark(bundle, reference):
    deliveries = {d.delivery_id: d for d in (*bundle.client_deliveries, *bundle.peer_deliveries)}
    scopes = {s.scope_id: s for s in (*bundle.scopes, *bundle.peer_scopes)}
    eligible = {s.scope_id for s in bundle.scopes if s.eligible}
    if reference not in deliveries:
        return "The requested reference delivery is unavailable at the cutoff.", set()
    anchor = deliveries[reference]
    rows = [r for r in bundle.outcome_reports if r.reported_on <= bundle.request.as_of]
    by_delivery = {i: [r for r in rows if r.delivery_id == i and r.stage == "funnel"] for i in deliveries}
    ref = next((r for r in by_delivery[reference] if r.event in RATE_EVENTS and _window(r)), None)
    if not ref:
        return f"{reference} lacks a cutoff-visible reference metric and reporting window.", {reference}
    details, sources, partial = _readout(anchor, ref, by_delivery[reference], bundle.request.as_of)
    for d in bundle.client_deliveries:
        if d.scope_id not in eligible or d.delivery_id == reference:
            continue
        for r in by_delivery[d.delivery_id]:
            if r.event not in RATE_EVENTS or not _window(r):
                continue
            local, ids, local_partial = _readout(d, r, by_delivery[d.delivery_id], bundle.request.as_of)
            a, b = _window(ref), _window(r)
            differences = [k for k in DIMENSIONS if getattr(scopes[anchor.scope_id], k) != getattr(scopes[d.scope_id], k)]
            reasons = []
            if ref.event != r.event:
                reasons.append("different measured events")
            elif WINDOW.sub("", ref.measurement_definition).strip() != WINDOW.sub("", r.measurement_definition).strip():
                reasons.append("different measurement definitions")
            if a[1] - a[0] != b[1] - b[0]:
                reasons.append("different window lengths")
            if partial or local_partial:
                reasons.append("incomplete reporting")
            if differences:
                reasons.append("different " + ", ".join(differences))
            if "unavailable" in details or "unavailable" in local:
                reasons.append("missing settled rate")
            verdict = ("A common engagement target is unsupported because of " + ", ".join(reasons) + "."
                       if reasons else "The matched measurements support a descriptive engagement comparison.")
            return (f"{details} {local} {verdict} Rollout still depends on the client's settled "
                    f"{bundle.request.success_event} and {bundle.request.secondary_metric}."), sources | ids
    return details + " No matching client reporting extract establishes a benchmark.", sources


def explain_diagnostics(bundle):
    q = bundle.request.question
    if match := re.search(r"\b(delivery_\d+) as the reference extract", q, re.I):
        return _benchmark(bundle, match[1])
    deck = "performance deck" in q.casefold()
    funnel = "final result disagree" in q.casefold()
    breakdown = "which breakdown matters" in q.casefold()
    if not (deck or funnel or breakdown):
        return "", set()
    eligible = {s.scope_id for s in bundle.scopes if s.eligible}
    scopes = {s.scope_id: s for s in bundle.scopes}
    varying = [k for k in DIMENSIONS if len({getattr(s, k) for s in scopes.values()}) > 1]
    engine = PerformanceEngine(bundle)
    lines, sources = [], set()
    if deck and not any(r.event == "planning_deck_credited_outcomes" for r in bundle.outcome_reports):
        return "", set()
    for d in bundle.client_deliveries:
        if funnel and d.scope_id not in eligible:
            continue
        rows = [r for r in bundle.outcome_reports if r.delivery_id == d.delivery_id]
        credit = next((r for r in rows if r.event == "planning_deck_credited_outcomes"), None)
        cohort = engine.cohort([d.delivery_id])
        detail = (f"{cohort.count} confirmed {bundle.request.success_event}" if cohort.qualifying.status == "confirmed"
                  else f"{bundle.request.success_event} is {cohort.qualifying.status}")
        if breakdown:
            scope = scopes[d.scope_id]
            dimensions = ", ".join(f"{k}={getattr(scope, k)}" for k in varying if getattr(scope, k) is not None)
            cost = cohort.cost.value
            efficiency = f", {cost:.2f} USD per qualifying outcome" if cohort.cost.status == "confirmed" else ""
            lines.append(f"{d.delivery_id} for {d.ad_id} in {d.scope_id} ({dimensions or scope.channel}, "
                         f"{'eligible' if scope.eligible else 'ineligible'}) recorded {detail}{efficiency}.")
        elif deck:
            if credit:
                lines.append(f"The planning deck credits {credit.count} on {d.delivery_id}. {credit.measurement_definition or ''}")
                sources.add(credit.report_id)
            lines.append(f"{d.delivery_id} served {d.ad_id} in {d.scope_id}: {detail}.")
        else:
            steps = [r for r in rows if r.stage == "funnel" and r.count is not None and
                     (not r.settles_on or r.settles_on <= bundle.request.as_of)]
            if not steps:
                continue
            counts = ", ".join(f"{r.count} {r.event}" for r in steps)
            lines.append(f"{d.delivery_id} for {d.ad_id} recorded funnel activity of {counts}; {detail}.")
            sources.update(r.report_id for r in steps)
        sources.update((d.delivery_id, d.scope_id, d.ad_id, *cohort.qualifying.source_ids))
    return " ".join(lines), sources
