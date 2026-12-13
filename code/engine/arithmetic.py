"""Exact arithmetic on counts, decimal currency and percentages."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from math import ceil, floor

from schemas import Metric, MetricStatus, Operator

Amount = int | Decimal | Fraction


def quotient(numerator: Amount, denominator: Amount) -> Fraction | None:
    return Fraction(numerator) / Fraction(denominator) if denominator > 0 else None


def number(value: Amount | None) -> int | float | None:
    if value is None:
        return None
    exact = Fraction(value)
    return int(exact) if exact.denominator == 1 else float(exact)


def metric(name: str, value: Amount | None, unit: str, status: MetricStatus,
           sources: list[str], inputs: dict) -> Metric:
    if value is None and status in {"confirmed", "projected"}:
        status = "unavailable"
    return Metric(name=name, value=number(value), unit=unit, status=status,
                  source_ids=list(dict.fromkeys(sources)), inputs=inputs)


def passes(value: Amount, operator: Operator, limit: Amount) -> bool:
    return value <= limit if operator == "<=" else value >= limit


def failure_headroom(numerator: int, denominator: int, operator: Operator, limit: Decimal) -> int:
    """Number of additional adverse events tolerable with the cohort held fixed."""
    threshold = Fraction(limit) * denominator / 100
    room = floor(threshold) - numerator if operator == "<=" else numerator - ceil(threshold)
    possible = denominator - numerator if operator == "<=" else numerator
    return max(0, min(possible, room))


def break_even_units(spend: Decimal, margin: Decimal) -> int | None:
    if spend == 0:
        return 0
    ratio = quotient(spend, margin)
    return ceil(ratio) if ratio is not None else None


def outcome_bounds(confirmed: int, unresolved: int | None) -> tuple[int, int | None]:
    """One potential qualifying unit per unresolved, disjoint candidate."""
    if confirmed < 0 or (unresolved is not None and unresolved < 0):
        raise ValueError("Cohort counts must be nonnegative")
    return confirmed, None if unresolved is None else confirmed + unresolved


@dataclass(frozen=True)
class TestSlot:
    name: str
    start: date
    assigned_per_arm: int
    available_per_arm: int
    daily_per_arm: int
    review_days: int
    total_usd: Decimal
    source_id: str

    def timeline(self, deadline: date | None, request_id: str) -> Metric:
        if self.daily_per_arm <= 0 or self.assigned_per_arm <= 0 or self.review_days < 0:
            raise ValueError("Invalid slot throughput or timing")
        days = ceil(Fraction(self.assigned_per_arm, self.daily_per_arm))
        result = self.start + timedelta(days=days + self.review_days)
        slack = (deadline - result).days if deadline else None
        return metric("test_readout_slack", slack, "days", "projected",
                      [request_id, self.source_id], {
                          "slot": self.name, "start_day_zero": self.start.isoformat(),
                          "distinct_required_per_arm": self.assigned_per_arm,
                          "approved_per_arm": self.available_per_arm, "daily_per_arm": self.daily_per_arm,
                          "fits_roster": self.assigned_per_arm <= self.available_per_arm,
                          "delivery_days": days, "review_days": self.review_days,
                          "estimated_result_date": result.isoformat(), "deadline": deadline.isoformat() if deadline else None,
                          "fits_deadline": result <= deadline if deadline else None,
                          "cost_usd_both_arms": str(self.total_usd),
                      })
