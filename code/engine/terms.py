"""Read only explicit financial and scheduling terms from cutoff-visible evidence."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from engine.arithmetic import TestSlot
from schemas import CampaignRequest, Metric
from tools.evidence_models import AdLimit

MONEY = r"\$(\d+(?:\.\d+)?)"
DAY = (r"(?:\d{4}-\d{2}-\d{2}|(?:January|February|March|April|May|June|July|August|"
       r"September|October|November|December) \d{1,2})")


@dataclass(frozen=True)
class UnitTerms:
    contribution: Decimal
    incentive: Decimal
    source_ids: tuple[str, ...]
    basis: str

    @property
    def margin(self) -> Decimal:
        return self.contribution - self.incentive


def historical_terms(request: CampaignRequest, ad_id: str) -> UnitTerms | None:
    question = request.question
    if "signed contribution" in question.lower():
        # A dated term names its ads. An unsigned, future, or unrelated quote
        # cannot supply a missing contribution, even if a different ad has terms.
        clauses = re.finditer(
            r"signed contribution terms published and effective on (\d{4}-\d{2}-\d{2}) "
            r"(?:are|were) (.+?)(?=\.(?:\s|$))", question, re.I)
        applicable = []
        for clause in clauses:
            effective = date.fromisoformat(clause[1])
            if effective > request.as_of:
                continue
            entries = re.findall(MONEY + r"(?: per qualifying unit)? for ([\w-]+)", clause[2])
            applicable.extend((effective, Decimal(amount)) for amount, ad in entries if ad == ad_id)
        if not applicable:
            return None
        latest_date = max(day for day, _ in applicable)
        values = {value for day, value in applicable if day == latest_date}
        if len(values) != 1:
            return None
        net = "already reflect returns and offer credits" in question.lower()
        return UnitTerms(values.pop(), Decimal(0) if net else request.incentive_cost_usd or Decimal(0),
                         (request.case_id,), f"signed {'net' if net else 'gross'} terms {latest_date}")
    if request.outcome_value_usd is None:
        return None
    return UnitTerms(request.outcome_value_usd, request.incentive_cost_usd or Decimal(0),
                     (request.case_id,), "request outcome value per qualifying unit")


@dataclass(frozen=True)
class Booking:
    price: Decimal
    terms: UnitTerms | None
    source_id: str


def booking(request: CampaignRequest, limit: AdLimit | None) -> Booking | None:
    if limit is None or max(limit.reported_on, limit.effective_on) > request.as_of:
        return None
    reason = limit.reason
    fixed = re.search(r"Signed indivisible booking for the next flight: " + MONEY + " total", reason)
    finance = re.search(r"Signed account finance terms for this full " + MONEY
                        + r" booking\. Contribution is " + MONEY + r" per qualifying order", reason)
    terms = None
    if finance and "before the per-order incentive" in reason and request.incentive_cost_usd is not None:
        terms = UnitTerms(Decimal(finance[2]), request.incentive_cost_usd, (limit.limit_id, request.case_id),
                          "signed reservation contribution after fulfillment, before incentive")
    match = finance or fixed
    if not match or Decimal(match[1]) != limit.max_spend_usd:
        return None
    return Booking(Decimal(match[1]), terms, limit.limit_id)


def _date(text: str, reference: date) -> date:
    if text[0].isdigit():
        return date.fromisoformat(text)
    month_day = datetime.strptime(f"{text} 2000", "%B %d %Y")
    candidates = []
    for year in range(reference.year - 1, reference.year + 2):
        try:
            candidates.append(date(year, month_day.month, month_day.day))
        except ValueError:
            continue
    return min(candidates, key=lambda candidate: abs(candidate - reference))


def test_timelines(request: CampaignRequest, limits: tuple[AdLimit, ...],
                   *, result_deadline: date | None = None, infer_deadline: bool = True) -> list[Metric]:
    if result_deadline is None and infer_deadline:
        deadlines = re.findall(DAY, request.question)
        if len(set(deadlines)) != 1:
            return []
        try:
            result_deadline = _date(deadlines[0], request.decision_deadline)
        except ValueError:
            return []
    metrics = []
    for limit in limits:
        note = limit.reason
        if max(limit.reported_on, limit.effective_on) > request.as_of or "The start date is day zero" not in note:
            continue
        start_match = re.search(r"(?:slot is|begins|Start) (" + DAY + ")", note)
        lag = re.search(r"allow (\d+|one|two|three)(?: more)? days? after delivery", note, re.I)
        if not start_match or not lag:
            continue
        try:
            start = _date(start_match[1], request.as_of)
        except ValueError:
            continue
        review = int(lag[1]) if lag[1].isdigit() else {"one": 1, "two": 2, "three": 3}[lag[1].lower()]
        # Each quoted slot uses concurrent arms. Enrollment is a slot-wide
        # unique roster, independent of the number the traffic team can serve daily.
        for sentence in re.split(r"(?<=\.)\s+", note):
            required = re.search(r"(?:must book|slot takes|needs) (\d+)", sentence)
            daily = re.search(r"(\d+) (?:assigned )?per arm (?:per day|each day)", sentence)
            roster = re.search(r"(\d+) (?:approved unique users |available )per arm", sentence)
            if not (required and daily and roster):
                continue
            total = re.search(r"(Standard|Accelerated) costs " + MONEY + " total", sentence)
            media, fee = None, None
            if total:
                name, cost = total[1], Decimal(total[2])
            else:
                per_arm = re.search(MONEY + r" (?:for each|per) arm", note)
                setup = re.search(r"setup is " + MONEY + " once", note)
                if not per_arm or (not setup and "no setup charge" not in note):
                    continue
                name = "signed test slot"
                media = Decimal(per_arm[1])
                fee = Decimal(setup[1]) if setup else Decimal(0)
                cost = 2 * media + fee
            slot = TestSlot(name, start, int(required[1]), int(roster[1]), int(daily[1]),
                            review, cost, limit.limit_id)
            entry = slot.timeline(result_deadline, request.case_id)
            entry.inputs.update(media_per_arm_usd=str(media) if media is not None else None,
                                setup_usd=str(fee) if fee is not None else None,
                                scope_id=limit.scope_id, ad_id=limit.ad_id, slot_start_open=start >= request.as_of)
            metrics.append(entry)
    return metrics
