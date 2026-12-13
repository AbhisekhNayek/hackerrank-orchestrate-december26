"""Select cutoff-visible snapshots and describe maturity without forecasting."""

import re
from collections.abc import Callable, Iterable
from datetime import date
from typing import TypeVar

from schemas import CampaignRequest
from tools.evidence_models import (
    Delivery, OutcomeReport, OutcomeResult, PartialReview, ReportStatus, SecondaryReport, SecondaryResult,
)

Record = TypeVar("Record")
SIGNED_RECONCILIATION = "signed seven-day reconciliation"


def latest(rows: Iterable[Record], key: Callable[[Record], tuple]) -> tuple[Record, ...]:
    """Keep the first row for each key. Callers order rows by precedence."""
    chosen: dict[tuple, Record] = {}
    for row in rows:
        chosen.setdefault(key(row), row)
    return tuple(chosen.values())


def select_outcomes(rows: tuple[OutcomeReport, ...], request: CampaignRequest) -> tuple[OutcomeReport, ...]:
    if SIGNED_RECONCILIATION in request.question.casefold():
        rows = tuple(row for row in rows if (
            row.event != request.success_event or row.stage != "outcome"
            or SIGNED_RECONCILIATION in (row.measurement_definition or "").casefold()
        ))
    return latest(rows, lambda row: (row.delivery_id, row.event, row.stage))


def outcome_status(row: OutcomeReport | None, as_of: date | None = None) -> ReportStatus:
    if row is None or as_of is not None and row.reported_on > as_of:
        return "unavailable"
    if as_of is not None and row.settles_on and row.settles_on > as_of:
        return "pending"
    if row.count is None:
        return "pending" if row.settles_on is not None else "unavailable"
    definition = (row.measurement_definition or "").casefold()
    if re.search(r"\b(?:partial[- ](?:window|export)|incomplete (?:review )?window)\b", definition):
        return "partial_window"
    return "confirmed"


def primary_results(
    deliveries: tuple[Delivery, ...], reports: tuple[OutcomeReport, ...], event: str, as_of: date | None = None,
) -> tuple[OutcomeResult, ...]:
    matching = {row.delivery_id: row for row in reports if row.stage == "outcome" and row.event == event}
    return tuple(OutcomeResult(row.delivery_id, event, outcome_status(matching.get(row.delivery_id), as_of),
                               matching.get(row.delivery_id)) for row in deliveries)


def secondary_status(row: SecondaryReport | None, minimum_window_days: int = 0, as_of: date | None = None) -> ReportStatus:
    if row is None or as_of is not None and row.reported_on > as_of:
        return "unavailable"
    if as_of is not None and row.settles_on and row.settles_on > as_of:
        return "pending"
    if row.numerator is None:
        return "pending" if row.settles_on is not None else "unavailable"
    if row.denominator in {None, 0}:
        return "unavailable"
    return "partial_window" if row.window_days < minimum_window_days else "confirmed"


def secondary_results(
    deliveries: tuple[Delivery, ...], reports: tuple[SecondaryReport, ...], request: CampaignRequest,
    minimum_window_days: int | None = None,
) -> tuple[SecondaryResult, ...]:
    matching = {row.delivery_id: row for row in reports if row.metric == request.secondary_metric}
    window_days = minimum_window_days
    if window_days is None:
        window_days = 7 if request.secondary_metric.startswith("seven_day_") else 0
    handoff = _partial_review(matching, request)
    results = []
    for delivery in deliveries:
        row = matching.get(delivery.delivery_id)
        partial = handoff.get(delivery.delivery_id)
        status = "partial_window" if partial else secondary_status(row, window_days, request.as_of)
        results.append(SecondaryResult(delivery.delivery_id, request.secondary_metric, status, row, partial))
    return tuple(results)


def _partial_review(reports: dict[str, SecondaryReport], request: CampaignRequest) -> dict[str, PartialReview]:
    # This handoff is in the request. Preserve it separately from the SQLite numerator.
    match = re.search(
        r"fixed (\d+)-checkout cohort:\s*(\d+) have been adjudicated and (\w+) (?:are|is) unresolved"
        r".*?audit handoff records (\d+) misroutes? among the (\d+) adjudicated checkouts",
        request.question, re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return {}
    size, reviewed, violations, reported_reviewed = (int(match.group(n)) for n in (1, 2, 4, 5))
    unresolved_text = match.group(3).casefold()
    unresolved = int(unresolved_text) if unresolved_text.isdecimal() else {"one": 1, "two": 2}.get(unresolved_text)
    if reviewed != reported_reviewed or not 0 <= violations <= reviewed < size or unresolved != size - reviewed:
        return {}
    candidates = [row for row in reports.values() if row.denominator == size and row.numerator is None]
    if len(candidates) != 1:
        return {}
    return {candidates[0].delivery_id: PartialReview(request.case_id, reviewed, size - reviewed, violations)}
