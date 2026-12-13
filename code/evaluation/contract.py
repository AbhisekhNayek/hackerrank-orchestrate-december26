"""Check case coverage and budget reconciliation independently of planning."""

from collections.abc import Iterable
from decimal import Decimal

from schemas import CampaignPlan, CampaignRequest


def check_contract(requests: Iterable[CampaignRequest], plans: Iterable[CampaignPlan]) -> list[str]:
    budgets = {item.case_id: item.budget_usd for item in requests}
    seen = set()
    errors = []
    for plan in plans:
        case_id = plan.case_id
        if case_id in seen:
            errors.append(f"{case_id}: duplicate plan")
            continue
        seen.add(case_id)
        if case_id not in budgets:
            errors.append(f"{case_id}: unexpected plan")
            continue
        keys = {(item.ad_variant_id, item.scope.scope_id) for item in plan.allocations_json}
        if len(keys) != len(plan.allocations_json):
            errors.append(f"{case_id}: duplicate placement")
        funded = sum(Decimal(str(item.allocation_usd)) for item in plan.allocations_json)
        if funded + Decimal(str(plan.unallocated_budget_usd)) != budgets[case_id]:
            errors.append(f"{case_id}: budget does not reconcile")
    errors.extend(f"{case_id}: missing plan" for case_id in sorted(budgets.keys() - seen))
    return errors
