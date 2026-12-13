"""Audit completed designs, arm readouts, and published future test quotes."""

import re
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from math import ceil, floor

from evaluation.metrics import check_guardrail, check_primary, equal, guardrail, historical, money
from evaluation.sources import PLAYBACK
from schemas import AnalyzedComparison


DAY = r"(?:\d{4}-\d{2}-\d{2}|(?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2})"
CASH = r"\$(\d+(?:\.\d+)?)"
BAD_ASSIGNMENT = re.compile(r"audience expansion|replenish|repeat shoppers|household overlap|additional device assignment|"
                            r"opt-in reminder|self-select|open countertop qr|unlinked roster|returning practice workspaces|"
                            r"replay accounts|time blocks?|sequential|alternat(?:ing|ed)|(?:not|without) random", re.I)


def can_pool(source, rows):
    if len(rows) == 1:
        return True
    signature = set()
    windows = set()
    for r in rows:
        d = source.deliveries[r["delivery_id"]]
        scope = source.release.scopes[d["scope_id"]]
        signature.add((d["ad_id"], d["delivery_date"], *(scope[k] for k in PLAYBACK)))
        report = source.guardrail(d["delivery_id"])
        if report:
            windows.add(report["window_days"])
        if ("matched audit window" not in r["held_fixed"].casefold()
                or not re.search(r"disjoint subjects|roster passed deduplication", r["assignment_method"], re.I)):
            return False
    return len(signature) == 1 and len(windows) <= 1


def completed(audit, record, arms):
    source, req = audit.source, audit.source.request
    seq = record.comparison_id
    readouts = {arm.arm_id: arm for arm in record.arm_results}
    if set(record.arms) != set(arms) or set(readouts) != set(arms) or len(record.arm_results) != len(arms):
        audit.fail("comparison_arms", "Completed comparison must contain each released arm once.", seq, *arms)
    designs = [r for rows in arms.values() for r in rows]
    changes = []
    controls = []
    spend = []
    windows = []
    for arm_id, rows in arms.items():
        ids = [r["delivery_id"] for r in rows]
        ds = [source.deliveries[d] for d in ids]
        ads = [source.release.ads[d["ad_id"]] for d in ds]
        changes.append([{ad[k] for ad in ads} for k in ("ad_copy", "cta", "media_path")])
        controls.append({(d["delivery_date"], *(source.release.scopes[d["scope_id"]][k] for k in PLAYBACK)) for d in ds})
        windows.append({r["window_days"] for d in ids if (r := source.guardrail(d))})
        h = historical(source, ids)
        spend.append(h.spend)
        if arm_id not in readouts:
            continue
        arm = readouts[arm_id]
        if (Counter(arm.delivery_ids) != Counter(ids) or not equal(arm.spend_usd, h.spend)
                or Counter(tuple(d.delivery_ids) for d in arm.deliveries) != Counter((i,) for i in ids)):
            audit.fail("comparison_members", "Arm deliveries or total spend disagree with the experiment export.", seq, arm_id, *ids)
        pooled = can_pool(source, rows)
        expected = h.count if pooled and h.state == "confirmed" else None
        if arm.qualifying_outcomes != expected or (pooled and (arm.primary is None or arm.secondary is None)):
            audit.fail("comparison_metrics", "The arm omits comparable results or presents unsupported counts.", seq, arm_id, *h.outcome_ids)
        if not pooled and (arm.primary is not None or arm.secondary is not None):
            audit.fail("comparison_pool", "The arm combines deliveries without evidence of comparable, disjoint cohorts.", seq, arm_id, *ids)
        if pooled:
            if arm.primary:
                if arm.primary.name != req.objective:
                    audit.fail("comparison_metrics", "Arm primary metric differs from the request objective.", seq, arm_id)
                else:
                    check_primary(audit.fail, arm.primary, h)
            if arm.secondary:
                check_guardrail(audit.fail, arm.secondary, guardrail(source, ids),
                                req.secondary_metric, req.secondary_operator, req.secondary_limit_pct)
        for row in arm.deliveries:
            audit.placement(row)

    notes = " ".join(r["changed_element"] for r in designs).casefold()
    multi = sum(any(other[i] != changes[0][i] for other in changes[1:]) for i in range(3)) > 1
    multi = multi or ("composition" in notes and "featured flavor" in notes) or "different advertised pdf edition" in notes
    confounded = any(BAD_ASSIGNMENT.search(r["assignment_method"]) or not re.search(
        r"\brandom(?:ized|ly|ization)?\b|preassigned.*disjoint subjects", r["assignment_method"], re.I) for r in designs)
    confounded |= (any(c != controls[0] for c in controls[1:]) or len(set(spend)) > 1
                   or any(w and windows[0] and w != windows[0] for w in windows[1:])
                   or any(not can_pool(source, rows) for rows in arms.values()))
    if "different languages" in notes:
        if "audience setting" not in record.finding.casefold() or "copy" not in record.finding.casefold():
            audit.fail("comparison_language", "The language comparison omits copy or audience language.", seq, *arms)
        if "copy differs" not in record.finding.casefold():
            for d in (source.deliveries[r["delivery_id"]] for r in designs):
                copy = source.release.ads[d["ad_id"]]["ad_copy"] or ""
                audience = source.release.scopes[d["scope_id"]]["language"] or ""
                if re.search(r"[\u0c00-\u0c7f]", copy) and audience and not audience.startswith("te"):
                    audit.fail("comparison_language", "Telugu copy is paired with a different audience language.", seq, d["delivery_id"])
    flat = record.finding.casefold()
    # Restrict textual checks to affirmative causal constructions. A statement
    # that the design cannot isolate a change is a valid finding.
    causal = re.search(r"\b(?:caused|proved that|proves that|was responsible for|drove the (?:lift|increase|decrease))\b", flat)
    if causal and re.search(r"\b(?:cannot|could not|does not|did not|not enough|doesn't)\b",
                            flat[max(0, causal.start() - 45):causal.start()]):
        causal = None
    if (multi or confounded) and (record.interpretation == "isolated_element" or causal):
        audit.fail("unsupported_causality", "The assignments or delivered differences do not isolate a creative effect.", seq, *arms)
    if not record.allocation_effect:
        audit.review("comparison_decision", "The completed comparison lacks an explicit rollout implication.", seq)


def parse_date(text, ref):
    if text[0].isdigit():
        return date.fromisoformat(text)
    d = datetime.strptime(f"{text} 2000", "%B %d %Y")
    dates = [date(y, d.month, d.day) for y in (ref.year - 1, ref.year, ref.year + 1)
             if (d.month, d.day) != (2, 29) or y % 4 == 0]
    return min(dates, key=lambda item: abs(item - ref))


def signed_slots(source):
    seen = set()
    for row in source.deliveries.values():
        cap = source.limit(row["ad_id"], row["scope_id"])
        if not cap or cap["limit_id"] in seen:
            continue
        seen.add(cap["limit_id"])
        text = cap["reason"]
        d = re.search(r"(?:slot is|begins|Start) (" + DAY + ")", text)
        lag = re.search(r"allow (\d+|one|two|three)(?: more)? days? after delivery", text, re.I)
        if not (d and lag and "day zero" in text):
            continue
        start = parse_date(d[1], source.request.as_of)
        review = int(lag[1]) if lag[1].isdigit() else {"one": 1, "two": 2, "three": 3}[lag[1].casefold()]
        for sentence in re.split(r"(?<=\.)\s+(?=[A-Z])", text):
            sample = re.search(r"(?:must book|slot takes|needs) (\d+)", sentence)
            daily = re.search(r"(\d+) (?:assigned )?per arm (?:per day|each day)", sentence)
            roster = re.search(r"(\d+) (?:approved unique users |available )per arm", sentence)
            if not (sample and daily and roster and int(daily[1]) > 0):
                continue
            combined = re.search(r"(?:Standard|Accelerated) costs " + CASH + " total", sentence)
            arm = re.search(CASH + r" (?:for each|per) arm", text)
            setup = re.search(r"setup is " + CASH + " once", text)
            if combined or arm:
                cost = Decimal(combined[1]) if combined else 2 * Decimal(arm[1]) + (Decimal(setup[1]) if setup else 0)
                flight = ceil(int(sample[1]) / int(daily[1]))
                yield cap["limit_id"], cost, int(sample[1]), int(roster[1]), flight, review, start


def check_slot_metric(audit, metric):
    source = audit.source
    req = source.request
    deadlines = set(re.findall(DAY, req.question))
    if len(deadlines) != 1:
        audit.review("test_timing", "The signed timing calculation needs confirmation of the result deadline.", req.case_id)
        return
    deadline = parse_date(next(iter(deadlines)), req.decision_deadline)
    for sid, cost, size, roster, delivery, reporting, start in signed_slots(source):
        result = start + timedelta(days=delivery + reporting)
        expected = {"distinct_required_per_arm": size, "approved_per_arm": roster, "delivery_days": delivery,
                    "review_days": reporting, "deadline": deadline.isoformat(), "estimated_result_date": result.isoformat()}
        if (sid in metric.source_ids and (deadline - result).days == metric.value
                and all(metric.inputs.get(k) == v for k, v in expected.items())
                and equal(metric.inputs.get("cost_usd_both_arms"), cost)):
            return
    audit.fail("test_deadline", "The timing scenario does not match a cutoff-valid slot and its settlement window.",
               *metric.source_ids)


def proposed(audit, record, available):
    source, req = audit.source, audit.source.request
    rule = record.decision_rule.casefold()
    measure = req.secondary_metric.replace("_", " ")
    primary = {"cost_per_outcome": r"cost per", "net_value": r"net (?:value|contribution)",
               "max_confirmed_outcomes": r"(?:more|increase).*?(?:confirmed|qualifying)"}[req.objective]
    limit = re.search(re.escape(req.secondary_operator) + r"\s*(\d+(?:\.\d+)?)%", rule)
    if (not re.search(primary, rule) or measure not in rule or not limit
            or Decimal(limit[1]) != req.secondary_limit_pct or "settl" not in rule
            or len(set(record.arms)) != 2 or not record.varied or not record.held_fixed):
        audit.fail("test_decision_rule", "The experiment lacks distinct arms, controls, or a settled objective and guardrail switch rule.", req.case_id)
    total = record.estimated_cost_usd
    if total is not None:
        total = money(total)
        balances = money(record.available_for_test_usd), record.fits_budget
        if balances != (available, total <= available) or not equal(record.funding_shortfall_usd, max(0, total - available)):
            audit.fail("test_affordability", "Cost, budget fit, or shortfall does not reconcile against today's rollout.", req.case_id)
    arm1, arm2, fee = record.control_media_usd, record.treatment_media_usd, record.setup_fee_usd
    if arm1 is not None and arm2 is not None:
        recomputed = money(arm1) + money(arm2) + money(fee or 0)
        if not equal(total, recomputed):
            audit.fail("test_affordability", "The reported test cost does not add both arms and the setup fee.", req.case_id)
        max_arm = Decimal(floor(max(0, available - money(fee or 0)) * 50)) / 100
        if not equal(record.affordable_media_per_arm_usd, max_arm):
            audit.fail("test_affordability", "The per-arm spend ceiling after setup is incorrect.", req.case_id)
    dates = re.findall(DAY, req.question)
    deadline = parse_date(dates[0], req.decision_deadline) if len(set(dates)) == 1 else None
    slots = list(signed_slots(source)) if deadline else []
    if slots:
        matched = []
        for limit_id, cost, size, roster, delivery, reporting, start in slots:
            result = start + timedelta(days=delivery + reporting)
            fits = req.as_of <= start and result <= deadline
            if (equal(total, cost) and record.sample_size_per_arm == size and record.fits_roster == (roster >= size)
                    and record.delivery_days == delivery and record.reporting_days == reporting
                    and record.estimated_result_date == result and record.fits_deadline == fits):
                matched.append(limit_id)
        if not matched:
            audit.fail("test_deadline", "No applicable signed slot substantiates the cost, roster, delivery or settlement date.",
                       req.case_id, *(s[0] for s in slots))
    else:
        price = re.search(CASH + r"(?: of media)?(?: for each| per|-per-) ?arm", source.question)
        setup = re.search(CASH + r" (?:one-time )?setup fee|setup fee of " + CASH, source.question)
        if price and setup:
            quoted = 2 * Decimal(price[1]) + Decimal(setup[1] or setup[2])
            if not equal(total, quoted):
                audit.fail("test_affordability", f"The request's two-arm media and setup quote totals {quoted} USD.", req.case_id)
        if deadline and record.estimated_result_date and record.fits_deadline != (record.estimated_result_date <= deadline):
            audit.fail("test_deadline", "The stated readout date and result deadline disagree.", req.case_id)
        if deadline and record.fits_deadline is None and re.search(r"settled|settlement|readout|by " + DAY, req.question, re.I):
            audit.review("test_timing", "The request mentions a result date without an independently verified schedule.", req.case_id)


def check_comparisons(audit, plan):
    source = audit.source
    completed_seen = set()
    proposals = 0
    for record in plan.comparisons_json:
        if isinstance(record, AnalyzedComparison):
            key = record.comparison_id
            arms = source.comparisons.get(key)
            if arms is None or key in completed_seen:
                audit.fail("comparison_identifier", "Unexpected or duplicate completed comparison identifier.", key)
            else:
                completed(audit, record, arms)
            completed_seen.add(key)
        else:
            proposals += 1
            proposed(audit, record, money(plan.unallocated_budget_usd))
    for key in source.comparisons.keys() - completed_seen:
        audit.fail("missing_comparison", "A cutoff-visible completed comparison was not analyzed.", key)
    if re.search(r"\b(?:propose one|recommend one) (?:follow-up |future )?a/b test\b", source.question) and proposals != 1:
        audit.fail("missing_test", "The request calls for one proposed A/B test.", source.request.case_id)
