"""Independently audit rollout constraints and objective suitability."""

import re
from collections import Counter
from decimal import Decimal
from fractions import Fraction
from math import floor

from evaluation.metrics import booking_price, contribution, guardrail, historical, money, obeys


def restrictions(q):
    ad = re.search(r"(?:fund|book|run|use|roll out)(?: today's rollout (?:with|on))? only (ad_\w+(?:(?:, | and )ad_\w+)*)", q)
    scope = re.search(r"(?:fund|book|run|use|roll out)(?: today's rollout)? only in (scope_\w+(?:(?:, | and )scope_\w+)*)", q)
    denied = set(re.findall(r"(?:do not|never)\s+(?:fund|book|run|use) (ad_[\w-]+)", q))
    return (set(re.findall(r"ad_\w+", ad[1])) if ad else None,
            set(re.findall(r"scope_\w+", scope[1])) if scope else None, denied)


def dollars(q, pattern):
    match = re.search(pattern, q)
    return Decimal(match[1]) if match else Decimal(0)


def shared_caps(source):
    for section in re.finditer(r"shared cap covers ([^.]+)\.((?:\s*the shared cap .+?\.(?=\s|$))+)", source.question):
        versions = [(day, Decimal(value)) for day, value in re.findall(
            r"published and effective on (\d{4}-\d\d-\d\d) (?:was|is) \$(\d+(?:\.\d+)?)", section[2])
                    if day <= source.cutoff]
        if versions:
            yield set(re.findall(r"\bad_[\w-]+", section[1])), max(versions)[1]


def signed_options(source):
    q = source.question
    lookup = {}
    for row in source.deliveries.values():
        ad, scope = row["ad_id"], row["scope_id"]
        settings = source.release.scopes[scope]
        if settings["eligible"] and settings["region"]:
            lookup[ad, settings["region"].casefold()] = ad, scope
    options = [[(lookup.get((ad, region)), int(price), int(units), int(num), int(den))]
               for price, ad, region, units, den, num in re.findall(
                   r"spend \$(\d+) on (ad_\w+) in ([\w -]+?) for (\d+) qualifying orders from (\d+) installs with "
                   r"(\d+) expected uninstalls?", q)]
    if len(options) == 2:
        options.append(options[0] + options[1])
    bundle = re.search(r"bundle: spend \$(\d+) on ([\w -]+?) (ad_\w+) for (\d+) qualifying orders and "
                       r"\$(\d+) on ([\w -]+?) (ad_\w+) for (\d+)\. the bundle projects (\d+) uninstalls? "
                       r"from (\d+) ([\w -]+?) installs and (\d+) from (\d+) ([\w -]+?) installs", q)
    if bundle:
        cohorts = {bundle[11]: (int(bundle[9]), int(bundle[10])), bundle[14]: (int(bundle[12]), int(bundle[13]))}
        options.append([(lookup.get((ad, region)), int(cost), int(count), *cohorts.get(region, (0, 0)))
                        for cost, region, ad, count in (bundle.group(1, 2, 3, 4), bundle.group(5, 6, 7, 8))])
    return options


def portfolio(audit, amounts):
    source, req = audit.source, audit.source.request
    market = re.search(r"([\d.]+)% uninstall cap in every funded market", source.question)
    choices = signed_options(source)
    if not choices:
        audit.review("signed_forecast", "The signed portfolio forecast needs review.", req.case_id)
        return {}
    feasible = []
    for option in choices:
        if any(not key or not den for key, _, _, _, den in option):
            continue
        total = sum(line[1] for line in option)
        n, d = (sum(line[i] for line in option) for i in (3, 4))
        if total > req.budget_usd or not obeys(Fraction(100 * n, d), req.secondary_operator, Fraction(req.secondary_limit_pct)):
            continue
        if market and any(Fraction(100 * n, d) > Fraction(market[1]) for _, _, _, n, d in option):
            continue
        valid = True
        for (ad, scope), price, units, _, _ in option:
            limit = source.limit(ad, scope)
            caps = source.release.scopes[scope]["max_spend_usd"], limit["max_spend_usd"] if limit else None
            if any(cap is not None and money(cap) < price for cap in caps) or (
                limit and limit["remaining_capacity"] is not None and units > limit["remaining_capacity"]
            ):
                valid = False
        if valid:
            feasible.append((sum(line[2] for line in option), -total, option))
    if feasible:
        best = max((units, cost) for units, cost, _ in feasible)
        for units, cost, option in feasible:
            if (units, cost) == best and amounts == {key: price for key, price, *_ in option}:
                return {key: units for key, _, units, *_ in option}
    if feasible or amounts:
        audit.fail("signed_forecast", "The rollout does not match an optimal authorized signed portfolio.", req.case_id)
    return {}


def check_portfolio_metric(audit, metric):
    source = audit.source
    ids = metric.source_ids
    options = signed_options(source)
    labels = ("first standalone", "second standalone", "both standalones", "overlapping bundle")
    option = dict(zip(labels, options)).get(metric.inputs.get("option"))
    if not option or any(key is None or den <= 0 for key, _, _, _, den in option):
        audit.fail("signed_forecast", "The projected option lacks an identifiable signed forecast.", *ids)
        return
    n, d = (sum(line[i] for line in option) for i in (3, 4))
    expected_rate = Fraction(n * 100, d)
    recorded_rate = metric.inputs.get("projected_secondary_pct")
    if (metric.status != "projected" or metric.value != sum(line[2] for line in option)
            or recorded_rate is None or abs(float(expected_rate) - recorded_rate) > 1e-9
            or metric.inputs.get("total_spend_usd") != sum(line[1] for line in option)):
        audit.fail("signed_forecast", "Projected outcomes, spending or weighted secondary rate disagree with signed terms.", *ids)


def check_allocations(audit, plan, trace):
    source, req = audit.source, audit.source.request
    q = source.question
    amounts, totals = Counter(), Counter()
    available = money(plan.unallocated_budget_usd)
    for a in plan.allocations_json:
        key = a.ad_variant_id, a.scope.scope_id
        if key in amounts:
            audit.fail("duplicate_placement", "The rollout repeats a placement.", *key)
        amount = money(a.allocation_usd)
        if amount * 100 != floor(amount * 100):
            audit.fail("currency_precision", "A rollout amount is not in whole cents.", *key)
        amounts[key] += amount
        totals[key[1]] += amount
    total = sum(amounts.values())
    if total > req.budget_usd:
        audit.fail("overspending", f"Rollout {total} USD exceeds the {req.budget_usd} USD budget.", req.case_id)
    if total + available != req.budget_usd:
        audit.fail("budget_reconciliation", f"Rollout {total} plus {available} does not equal {req.budget_usd} USD.", req.case_id)
    if available * 100 != floor(available * 100):
        audit.fail("currency_precision", "The balance is not in whole cents.", req.case_id)
    signed = "signed media plan offers" in q and "fixed booking options" in q
    projected = portfolio(audit, amounts) if signed else {}
    allowed_ads, allowed_scopes, denied = restrictions(q)
    reserve = dollars(q, r"\b(?:reserve|set aside|hold back|leave) \$(\d+(?:\.\d+)?) (?:unallocated|(?:of the budget )?for (?:the|a) (?:test|experiment|contingency|reserve))")
    minimum = dollars(q, r"\b(?:fund|spend|allocate|commit) at least \$(\d+(?:\.\d+)?) (?:on|to|for) (?:today's |the )?rollout")
    block = dollars(q, r"\bone more \$(\d+(?:\.\d+)?) block")
    one = block or re.search(r"\b(?:at most|only|just) one (?:complete block|placement|booking|reservation|creative)", q)
    min_units = re.search(r"require at least (\d+) confirmed outcomes", q)
    shared = list(shared_caps(source))
    if total and (total + reserve > req.budget_usd or total < minimum or req.decision_deadline < req.as_of):
        audit.fail("authorization", "The rollout violates a reserve, rollout minimum, or authorization deadline.", req.case_id)
    if one and len(amounts) > 1:
        audit.fail("authorization", "The request authorizes only one booking or placement.", req.case_id)
    for ads, cap in shared:
        if sum(v for (ad, _), v in amounts.items() if ad in ads) > cap:
            audit.fail("shared_cap", f"The dated shared cap is {cap} USD.", req.case_id, *sorted(ads))
    for scope, scope_spend in totals.items():
        row = source.release.scopes.get(scope)
        if row and row["max_spend_usd"] is not None and scope_spend > money(row["max_spend_usd"]):
            audit.fail("scope_cap", f"Combined spend {scope_spend} USD exceeds the scope cap {row['max_spend_usd']} USD.", scope)
    metrics = {(m.ad_variant_id, m.scope.scope_id): tuple(m.delivery_ids) for m in plan.decision_metrics_json}
    candidates = {(c.get("ad_id"), c.get("scope_id")): c for c in trace.get("allocation_candidates", [])}
    models = {}
    for key in sorted({(d["ad_id"], d["scope_id"]) for d in source.deliveries.values()} | amounts.keys()):
        ad, scope = key
        funded = amounts[key]
        row = source.release.scopes.get(scope, {})
        ids = tuple(d for d, r in source.deliveries.items() if (r["ad_id"], r["scope_id"]) == key)
        if funded and (not source.ad_valid(ad, False) or not ids):
            audit.fail("ad_ownership", "Funded ad is not a delivered client placement for this request.", ad, scope)
        if not row.get("eligible") or row.get("case_id") != req.case_id:
            if funded:
                audit.fail("ineligible_placement", "The funded scope is ineligible or belongs to another request.", scope, ad)
            continue
        if not ids:
            continue
        if ad in denied or allowed_ads is not None and ad not in allowed_ads or allowed_scopes is not None and scope not in allowed_scopes:
            if funded:
                audit.fail("authorization", "A funded placement falls outside the request's restrictions.", ad, scope)
            continue
        if funded and not metrics.get(key):
            audit.fail("missing_metrics", "Funded placement lacks decision metric evidence.", ad, scope)
        if len(ids) != 1:
            if not funded:
                continue
            audit.review("allocation_cohort", "Review the forecast cohort across multiple deliveries.", *ids)
            reported = metrics.get(key, ())
            if not reported or not set(reported).issubset(ids):
                continue
            ids = reported
        h, sec = historical(source, ids), guardrail(source, ids)
        limit = source.limit(ad, scope)
        refs = (*ids, limit["limit_id"]) if limit else ids
        cap = money(limit["max_spend_usd"]) if limit and limit["max_spend_usd"] is not None else req.budget_usd
        if funded > cap:
            audit.fail("ad_cap", f"{funded} USD exceeds the applicable cap of {cap} USD.", ad, scope, *refs)
        price = booking_price(limit) or block
        if funded and price and funded != price:
            audit.fail("indivisible_booking", f"The signed block costs {price} USD.", *refs)
        note = limit["reason"].casefold() if limit else ""
        catalog = source.release.ads[ad]
        assets = source.release.media_paths(catalog)
        copy = catalog["ad_copy"] or ""
        cta = catalog["cta"] or ""
        incompatible = ("caption-only placement" in note and (
                        assets or cta.casefold() != "install now" or not re.search(r"pick.up|pickup", copy, re.I))
                        or "requires the offer explanation in telugu body copy" in note
                        and (not re.search(r"[\u0c00-\u0c7f]", copy) or not assets)
                        or "paid unit accepts exactly one image" in note
                        and (len(assets) != 1 or not re.search(r"\.(?:jpg|jpeg|png)$", assets[0], re.I)))
        if incompatible and funded:
            audit.fail("placement_compatibility", "The catalog creative fails a signed placement condition.", ad, scope, *refs)
        catalog_condition = ("requires the offer explanation in telugu body copy" in note
                             or "caption-only placement" in note or "signed off only the english body copy" in note)
        visual = not catalog_condition and any(term in f"{q} {note}" for term in (
                     "placement approval requires", "signed placement conditions", "signed creative and destination",
                     "storefront image must", "signed render", "only cleared render", "signed trafficking handoff",
                     "mobile video clearance", "approved presentation", "placement sign-off", "check the address visible"))
        if visual and funded:
            inspected = any(m.get("target", {}).get("ad_id") == ad and m.get("state") == "inspected" and m.get("observation")
                            for m in trace.get("creative", {}).get("media", []))
            if inspected:
                audit.review("placement_clearance", "Review the inspection against signed placement wording.", ad, scope, *refs)
            else:
                audit.fail("unsupported_placement", "Creative-dependent authorization lacks a verified inspection.", ad, scope, *refs)
        passes = sec.passed is True and (sec.state == "confirmed" or "worst-case rate" in q)
        if funded and not passes and key not in projected:
            audit.fail("allocation_guardrail", "Funded placement lacks applicable evidence clearing the guardrail.", ad, scope, *sec.report_ids)
        confirmed = h.state == "confirmed" and h.count and h.spend > 0 and (
            not min_units or h.count >= int(min_units[1]))
        if funded and not confirmed and key not in projected:
            audit.fail("unsupported_allocation", "Funded placement lacks a positive mature outcome rate or misses a stated minimum.", *refs, *h.outcome_ids)
        zero_ok = True
        if "zero live-mode misroutes" in q or "clean live-mode audit" in q:
            zero = guardrail(source, ids, "live_mode_misrouting_rate", "<=", 0)
            zero_ok = zero.state == "confirmed" and zero.passed is True
            if funded and not zero_ok:
                audit.fail("allocation_guardrail", "The signed zero-misroute condition did not clear.", *refs, *zero.report_ids)
        if not confirmed and key not in projected:
            continue
        productivity = Fraction(h.count) / Fraction(h.spend) if confirmed else Fraction(0)
        units = projected.get(key, floor(Fraction(funded) * productivity) if price else Fraction(funded) * productivity)
        capacity = limit["remaining_capacity"] if limit else None
        if funded and capacity is not None and units > capacity:
            audit.fail("fulfillment_capacity", f"The rollout projects {units} units against capacity {capacity}.", ad, scope, *refs)
        margin = contribution(source, ad)
        if match := re.search(r"contribution is \$(\d+(?:\.\d+)?) per qualifying order", note):
            margin = Decimal(match[1]) - (req.incentive_cost_usd or 0)
        slope = productivity if req.objective != "net_value" else productivity * Fraction(margin or 0) - 1
        if funded and req.objective == "net_value" and units * Fraction(margin or 0) <= Fraction(funded):
            audit.fail("objective_value", "Funded spend has nonpositive incremental contribution.", *refs, *h.outcome_ids)
        scope_cap = money(row["max_spend_usd"]) if row["max_spend_usd"] is not None else req.budget_usd
        if capacity is not None and productivity and not price:
            cap = min(cap, Decimal(floor(100 * capacity / productivity)) / 100)
        if passes and zero_ok and not price and not visual and not incompatible and slope > 0:
            models[key] = (slope, min(cap, scope_cap), scope_cap)
        if key in candidates and candidates[key].get("allocation_cents") != int(funded * 100):
            audit.fail("trace_allocation", "The candidate ledger disagrees with this placement's rollout amount.", *key)
    complex_rules = any((one, shared, signed, reserve, minimum, "clearance" in q, "signed" in q, "only" in q))
    if not complex_rules and set(amounts) <= models.keys() and not trace.get("creative", {}).get("media_required"):
        cent = Decimal(".01")
        for key, (score, cap, scope_cap) in sorted(models.items()):
            if amounts[key] + cent > cap:
                continue
            other_scope_slack = totals[key[1]] + cent <= scope_cap
            if available >= cent and other_scope_slack:
                audit.fail("objective_witness", "An eligible positive-yield placement could use an unspent cent.", *key)
                break
            weaker = next((other for other in amounts if models[other][0] < score
                           and (other[1] == key[1] or other_scope_slack)), None)
            if weaker:
                audit.fail("objective_witness", "Moving a cent from a funded placement increases objective yield.", *weaker, *key)
                break
