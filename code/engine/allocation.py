"""Authorize placements and maximize the incremental objective."""

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from itertools import combinations
from math import floor

from engine.allocation_solver import Lot, optimize
from engine.authorization import Authorization, cents, clearance, parse_authorization
from engine.case_metrics import CaseMetrics
from engine.performance import Cohort, PerformanceEngine
from engine.terms import booking, historical_terms
from schemas import Allocation, EvidenceRef, ScopeRef
from tools.evidence_models import AdLimit, EvidenceBundle

Key = tuple[str, str]  # (scope_id, ad_id)
Block = tuple[Fraction, int, Key]  # (negative objective value, cents, placement)


@dataclass(frozen=True)
class Exclusion:
    code: str
    detail: str


@dataclass
class Candidate:
    scope_id: str
    ad_id: str
    source_ids: list[str]
    reasons: list[Exclusion] = field(default_factory=list)
    inputs: dict = field(default_factory=dict)
    eligible: bool = False
    allocation_cents: int = 0

    def exclude(self, code: str, detail: str) -> None:
        self.reasons.append(Exclusion(code, detail))


@dataclass(frozen=True)
class AllocationResult:
    allocations: list[Allocation]
    unallocated_usd: Decimal
    candidates: list[Candidate]
    references: list[EvidenceRef]
    rationale: str
    solver: str
    booking_options: list[dict]


def _cap_failures(spend: dict[Key, int], budget: int, scopes: dict[str, int],
                  groups: dict[frozenset[str], int]) -> list[str]:
    by_scope = defaultdict(int)
    for (scope, _), amount in spend.items():
        by_scope[scope] += amount
    failures = []
    if sum(spend.values()) > budget:
        failures.append("budget_or_reserve")
    if any(amount > scopes[scope] for scope, amount in by_scope.items()):
        failures.append("scope_cap")
    if any(sum(amount for (_, ad), amount in spend.items() if ad in group) > cap for group, cap in groups.items()):
        failures.append("shared_cap")
    return failures


def _signed_portfolio(metrics: CaseMetrics, candidates: dict[Key, Candidate], limits: dict[Key, AdLimit],
                      budget: int, scopes: dict[str, int], auth: Authorization) -> tuple[dict[Key, int], list[dict]]:
    ranked, ledger = [], []
    for option in metrics.case_calculations:
        if option.name != "signed_booking_outcomes":
            continue
        lines = option.inputs["lines"]
        spend = {(line["scope_id"], line["ad_id"]): line["spend_usd"] * 100 for line in lines}
        failures = _cap_failures(spend, budget, scopes, auth.groups)
        if not option.inputs["meets_account_limit"] or option.inputs["meets_market_limits"] is False:
            failures.append("projected_secondary_limit")
        if len(spend) != len(lines):
            failures.append("repeated_placement")
        for line in lines:
            key = line["scope_id"], line["ad_id"]
            if line["qualifying"] < auth.minimum_outcomes:
                failures.append("minimum_qualifying_outcomes")
            if key not in candidates or candidates[key].reasons:
                failures.append("placement_not_authorized")
            limit = limits.get(key)
            if limit and limit.max_spend_usd is not None and spend[key] > cents(limit.max_spend_usd):
                failures.append("ad_scope_cap")
            if limit and limit.remaining_capacity is not None and line["qualifying"] > limit.remaining_capacity:
                failures.append("fulfillment_capacity")
        if sum(spend.values()) < auth.minimum_rollout:
            failures.append("minimum_rollout")
        ledger.append({"option": option.inputs["option"], "source_ids": option.source_ids,
                       "inputs": option.inputs, "reasons": sorted(set(failures))})
        if not failures and option.value is not None and option.value > 0:
            ranked.append((-option.value, sum(spend.values()), tuple(sorted(spend)), spend))
    return (min(ranked, key=lambda row: row[:3])[3] if ranked else {}), ledger


def _qualify(row: Candidate, cohort: Cohort, bundle: EvidenceBundle, auth: Authorization) -> None:
    request = bundle.request
    row.source_ids = list(dict.fromkeys([*row.source_ids, *cohort.qualifying.source_ids,
                                        *cohort.secondary.source_ids]))
    row.inputs.update(historical_spend_usd=str(cohort.spend), qualifying_outcomes=cohort.count,
                      outcome_status=cohort.qualifying.status, secondary_status=cohort.secondary.status,
                      meets_secondary_limit=cohort.secondary.meets_limit)
    if cohort.qualifying.status != "confirmed":
        row.exclude("outcome_" + cohort.qualifying.status, "Confirmed qualifying outcomes are required.")
    elif not cohort.count or cohort.spend <= 0:
        row.exclude("no_positive_outcome_rate", "Positive qualifying outcomes and historical spend are required.")
    elif cohort.count < auth.minimum_outcomes:
        row.exclude("below_minimum_outcomes", f"The request requires at least {auth.minimum_outcomes} confirmed outcomes.")
    secondary = cohort.secondary
    bound_authorized = (secondary.status == "partial_window" and secondary.meets_limit is True
                        and "worst-case rate" in request.question.casefold())
    if secondary.meets_limit is not True or (secondary.status != "confirmed" and not bound_authorized):
        code = "secondary_limit_failed" if secondary.meets_limit is False else "secondary_" + secondary.status
        row.exclude(code, f"The cutoff evidence does not clear the {request.secondary_metric} limit.")
    if auth.require_live_audit:
        ids = {delivery.delivery_id for delivery in cohort.deliveries}
        audits = [r for r in bundle.secondary_reports if r.delivery_id in ids and r.metric == "live_mode_misrouting_rate"
                  and r.reported_on <= request.as_of]
        row.source_ids.extend(a.report_id for a in audits if a.report_id not in row.source_ids)
        if {a.delivery_id for a in audits} != ids or any(
                a.numerator != 0 or not a.denominator or a.denominator < 0 or
                (a.settles_on and a.settles_on > request.as_of) for a in audits):
            row.exclude("live_mode_audit_failed", "An independently settled zero-misroute audit is required.")


def _price(row: Candidate, cohort: Cohort, bundle: EvidenceBundle, auth: Authorization, limit: AdLimit | None,
           budget: int, scopes: dict[str, int]) -> tuple[Lot | None, Block | None]:
    request = bundle.request
    key = row.scope_id, row.ad_id
    rate = Fraction(cohort.count) / Fraction(cohort.spend)
    quote = booking(request, limit)
    if quote and quote.price * 100 != (quote.price * 100).to_integral_value():
        row.exclude("non_cent_fixed_price", "The indivisible quote cannot be rounded to a payable price.")
        return None, None
    terms = (quote.terms if quote else None) or historical_terms(request, row.ad_id)
    score = rate
    if request.objective == "net_value":
        if terms is None:
            row.exclude("missing_value_terms", "No applicable signed or request unit economics were established.")
            return None, None
        score = rate * Fraction(terms.margin) - 1
        row.inputs.update(net_per_dollar=str(score), contribution_usd=str(terms.contribution),
                          incentive_usd=str(terms.incentive))
        if score <= 0:
            row.exclude("nonpositive_net_value", "Each incremental dollar would contribute zero or negative net value.")
            return None, None
    cap = budget
    if limit and limit.max_spend_usd is not None:
        cap = min(cap, cents(limit.max_spend_usd))
    price = cents(quote.price) if quote else auth.block_price
    if limit and limit.remaining_capacity is not None and price is None:
        capacity_cap = floor(100 * limit.remaining_capacity / rate)
        row.inputs["capacity_cap_cents"] = capacity_cap
        cap = min(cap, capacity_cap)
    row.inputs.update(outcomes_per_dollar=str(rate), marginal_score=str(score), individual_cap_cents=cap)
    if price is not None:
        count = floor(Fraction(price, 100) * rate)
        value = count * Fraction(terms.margin) - Fraction(price, 100) if request.objective == "net_value" else count
        row.inputs.update(fixed_price_cents=price, projected_units=count, fixed_objective_value=str(value))
        if limit and limit.remaining_capacity is not None and count > limit.remaining_capacity:
            row.exclude("fulfillment_capacity", "The full block exceeds remaining qualifying units.")
        if value <= 0:
            row.exclude("nonpositive_block_value", "The whole block yields no positive objective value.")
        if price <= 0 or price > cap:
            row.exclude("fixed_price_exceeds_cap", "The indivisible price exceeds the available placement or budget cap.")
        for failure in _cap_failures({key: price}, budget, scopes, auth.groups):
            row.exclude(failure, "The full block exceeds a binding spending limit.")
        if auth.max_choices == 1 and price < auth.minimum_rollout:
            row.exclude("minimum_rollout", "The full block falls below the required rollout minimum.")
        return None, (-value, price, key) if not row.reasons else None
    if auth.fixed_only:
        row.exclude("missing_fixed_quote", "The request permits complete signed bookings only.")
    elif cap <= 0:
        row.exclude("no_budget_or_capacity", "There is no spendable cent after applying reserves and capacity.")
    else:
        return Lot(key, cap, score), None
    return None, None


def _mixed_bookings(lots: list[Lot], blocks: list[Block], budget: int, scopes: dict[str, int],
                    auth: Authorization) -> dict[Key, int]:
    """Enumerate indivisible quotes and solve the remaining cent allocations."""
    scores = {lot.key: lot.score for lot in lots}
    best = (Fraction(0), 0, ())
    result = {}
    for count in range(len(blocks) + 1):
        for option in combinations(blocks, count):
            booked = {key: price for _, price, key in option}
            if _cap_failures(booked, budget, scopes, auth.groups):
                continue
            already_spent = sum(booked.values())
            available_scopes = scopes.copy()
            available_groups = auth.groups.copy()
            for (scope, ad), price in booked.items():
                available_scopes[scope] -= price
                for group in available_groups:
                    if ad in group:
                        available_groups[group] -= price
            flexible = optimize(lots, budget - already_spent, available_scopes, available_groups,
                                minimum=max(0, auth.minimum_rollout - already_spent))
            spend = {**booked, **flexible}
            total = sum(spend.values())
            if total < auth.minimum_rollout:
                continue
            value = -sum(negated for negated, _, _ in option) + sum(
                scores[key] * Fraction(amount, 100) for key, amount in flexible.items())
            rank = (-value, total, tuple(sorted(spend.items())))
            if rank < best:
                best, result = rank, spend
    return result


def allocate(bundle: EvidenceBundle, metrics: CaseMetrics) -> AllocationResult:
    request = bundle.request
    auth = parse_authorization(request)
    budget = max(0, cents(request.budget_usd) - auth.reserve)
    scopes = {s.scope_id: s for s in (*bundle.scopes, *bundle.peer_scopes)}
    scope_caps = {sid: cents(s.max_spend_usd) if s.max_spend_usd is not None else budget for sid, s in scopes.items()}
    catalog = {ad.ad_id: ad for ad in (*bundle.client_ads, *bundle.peer_ads)}
    limits = {}
    for limit in sorted(bundle.ad_limits, key=lambda row: (row.effective_on, row.reported_on, row.limit_id)):
        if max(limit.effective_on, limit.reported_on) <= request.as_of:
            limits[limit.scope_id, limit.ad_id] = limit
    engine = PerformanceEngine(bundle)
    delivery_ids = defaultdict(list)
    for row in (*bundle.client_deliveries, *bundle.peer_deliveries):
        delivery_ids[row.scope_id, row.ad_id].append(row.delivery_id)
    for key in limits:
        delivery_ids.setdefault(key, [])
    scope_clearances = {key[0] for key, limit in limits.items()
                        if (ad := catalog.get(key[1])) and clearance(ad, limit, auth) is not None}
    common_clearances = {key[0]: limit for key, limit in limits.items()
                         if "both trial variants" in limit.reason.casefold()}
    placements = {}
    lots, fixed = [], []
    booking_options = []
    for key, all_ids in sorted(delivery_ids.items()):
        scope_id, ad_id = key
        scope, ad, limit = scopes.get(scope_id), catalog.get(ad_id), limits.get(key)
        ids = [i for i in all_ids if i in engine.deliveries]
        sources = [request.case_id, scope_id, ad_id, *ids]
        if limit:
            sources.append(limit.limit_id)
        row = Candidate(scope_id, ad_id, sources, inputs={
            "as_of": request.as_of.isoformat(),
            "scope_region": scope.region if scope else None,
            "scope_audience": scope.audience if scope else None,
            "scope_channel": scope.channel if scope else None,
            "scope_language": scope.language if scope else None,
            "ad_source": ad.ad_source if ad else None,
            "scope_cap_cents": cents(scope.max_spend_usd) if scope and scope.max_spend_usd is not None else None,
            "rollout_budget_cents": budget,
            "reserve_cents": auth.reserve,
            "required_minimum_rollout_cents": auth.minimum_rollout,
            "applicable_shared_caps": [{"ad_ids": sorted(group), "cap_cents": cap} for group, cap in auth.groups.items()
                                       if ad_id in group],
            "ad_cap_cents": cents(limit.max_spend_usd) if limit and limit.max_spend_usd is not None else None,
            "remaining_capacity": limit.remaining_capacity if limit else None,
        })
        placements[key] = row
        if ad is None or ad.ad_source != "campaign" or ad.campaign_id != request.campaign_id:
            row.exclude("not_client_ad", "The ad lacks matching client campaign ownership.")
        if scope is None or scope.case_id != request.case_id or scope.eligible is not True:
            row.exclude("ineligible_scope", "The scope lacks current case eligibility.")
        if scope and scope.max_spend_usd is not None and scope_caps[scope_id] <= 0:
            row.exclude("scope_closed", "The scope has no available spending capacity.")
        if limit and limit.max_spend_usd is not None and limit.max_spend_usd <= 0:
            row.exclude("ad_scope_closed", "A current ad-by-scope limit closes this placement.")
        if limit and limit.remaining_capacity is not None and limit.remaining_capacity <= 0:
            row.exclude("fulfillment_closed", "There are no remaining qualifying fulfillment units.")
        if (auth.allowed_ads is not None and ad_id not in auth.allowed_ads) or ad_id in auth.denied_ads:
            row.exclude("request_restriction", "The request's ad authorization excludes this variant.")
        if auth.allowed_scopes is not None and scope_id not in auth.allowed_scopes:
            row.exclude("request_scope_restriction", "The request's rollout authorization excludes this scope.")
        if auth.unresolved:
            row.exclude("authorization_unresolved", auth.unresolved)
        if ad is not None:
            common = common_clearances.get(scope_id)
            restriction = clearance(ad, limit or common, auth)
            if common and common is not limit and (limit is None or "both trial variants" not in limit.reason.casefold()):
                if common.limit_id not in row.source_ids:
                    row.source_ids.append(common.limit_id)
                restriction = restriction or clearance(ad, common, auth)
            if restriction is None and limit is None and scope_id in scope_clearances:
                restriction = ("placement_clearance_unverified", "This scope has specific signed placement conditions.")
            if restriction:
                row.exclude(*restriction)
        # The signed package supplies prospective cohorts and its own account-wide approval rule.
        if auth.signed_portfolio:
            row.eligible = not row.reasons
            continue
        if not ids:
            row.exclude("no_delivery", "The placement has no cutoff-visible client delivery.")
            continue
        pool_source = next((test.comparison_id for test in bundle.comparisons for arm in test.arms
                            if set(ids) == {member.delivery_id for member in arm.members}), None)
        try:
            cohort = engine.cohort(ids, pooling_source=pool_source)
        except ValueError:
            row.exclude("unverified_pool", "The deliveries lack a comparable, disjoint qualifying cohort.")
            continue
        _qualify(row, cohort, bundle, auth)
        if row.reasons:
            continue
        lot, block = _price(row, cohort, bundle, auth, limit, budget, scope_caps)
        if lot:
            lots.append(lot)
        if block:
            fixed.append(block)
        row.eligible = not row.reasons

    if auth.signed_portfolio:
        spend, booking_options = _signed_portfolio(metrics, placements, limits, budget, scope_caps, auth)
        solver = "signed_portfolio_enumeration"
    elif auth.fixed_only:
        spend = {}
        if fixed:
            _, price, key = min(fixed)
            spend[key] = price
        solver = "fixed_block_enumeration"
    elif auth.max_choices == 1:
        options = [optimize([lot], budget, scope_caps, auth.groups, auth.minimum_rollout) for lot in lots]
        scores = {lot.key: lot.score for lot in lots}
        ranked = [(-sum(scores[k] * Fraction(v, 100) for k, v in option.items()),
                   sum(option.values()), tuple(sorted(option)), option) for option in options if option]
        ranked.extend((value, price, (key,), {key: price}) for value, price, key in fixed)
        spend = min(ranked, key=lambda item: item[:3])[3] if ranked else {}
        solver = "single_placement_enumeration"
    elif fixed:
        spend = _mixed_bookings(lots, fixed, budget, scope_caps, auth)
        solver = "fixed_and_flexible_enumeration"
    else:
        spend = optimize(lots, budget, scope_caps, auth.groups, auth.minimum_rollout)
        solver = "integer_min_cost_flow" if auth.groups else "marginal_greedy"
    if sum(spend.values()) < auth.minimum_rollout:
        spend = {}
    assert not _cap_failures(spend, budget, scope_caps, auth.groups)
    spent = sum(spend.values())
    if not spent and auth.minimum_rollout:
        for row in placements.values():
            if row.eligible:
                row.exclude("minimum_rollout_unmet", "Available approved spend falls below the required rollout minimum.")
    for key, row in placements.items():
        row.allocation_cents = spend.get(key, 0)
        if not row.allocation_cents and not row.reasons:
            scope_used = sum(amount for (scope, _), amount in spend.items() if scope == key[0])
            if spent >= budget:
                row.exclude("rollout_budget_exhausted", "Other allocations exhausted the authorized rollout budget.")
            if scope_used >= scope_caps[key[0]]:
                row.exclude("scope_cap_consumed", "Other variants consumed the shared scope cap.")
            for group, cap in auth.groups.items():
                if key[1] in group and sum(amount for (_, ad), amount in spend.items() if ad in group) >= cap:
                    row.exclude("shared_cap_consumed", "Other placements consumed the applicable shared ad cap.")
            if not row.reasons:
                row.exclude("not_selected", "The selected placements provide a better objective or win the deterministic tie-break.")

    order = sorted(spend, key=lambda k: (-Fraction(placements[k].inputs.get("marginal_score", "0")), k))
    allocations = [Allocation(ad_variant_id=ad, scope=ScopeRef(scope_id=scope),
                              allocation_usd=float(Decimal(spend[scope, ad]) / 100)) for scope, ad in order]
    refs = [EvidenceRef(source_id=limit.limit_id, detail=limit.reason)
            for key, limit in limits.items() if key in placements]
    left = request.budget_usd - Decimal(spent) / 100
    if allocations:
        booked = ", ".join(f"{ad} in {scope} ({Decimal(spend[scope, ad]) / 100:.2f} USD)" for scope, ad in order)
        rationale = f"Book {booked} under the {request.objective.replace('_', ' ')} objective. {left:.2f} USD remains unallocated."
    else:
        codes = sorted({reason.code for row in placements.values() for reason in row.reasons
                        if reason.code not in {"not_client_ad", "ineligible_scope"}})
        details = ", ".join(code.replace("_", " ") for code in codes)
        rationale = f"Leave {left:.2f} USD unallocated. " + (f"Booking constraints include {details}." if details
                                                             else "No supported eligible booking was established.")
    return AllocationResult(allocations, left, list(placements.values()), refs, rationale, solver, booking_options)
