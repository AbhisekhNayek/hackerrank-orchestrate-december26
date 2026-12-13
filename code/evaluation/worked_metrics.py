"""Offline comparison of published metric fields. Worked outputs are evaluation inputs only."""

import argparse
import json
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path

from agent import plan_case
from config import REPO_ROOT
from schemas import DecisionMetrics
from tools.csv_io import read_plans
from tools.evidence import EvidenceStore


@dataclass
class SampleComparison:
    cases: int = 0
    worked_placements: int = 0
    matched_placements: int = 0
    additional_deliveries: int = 0
    additional_eligible_deliveries: int = 0
    discrepancies: list[str] = field(default_factory=list)
    matched_allocation_cases: int = 0
    worked_allocations: int = 0
    matched_allocations: int = 0
    allocation_discrepancies: list[dict] = field(default_factory=list)
    worked_comparisons: int = 0
    matched_comparison_cases: int = 0
    comparison_discrepancies: list[str] = field(default_factory=list)


def differences(expected: dict, actual: dict, path: str = "") -> list[str]:
    errors = []
    for field_name, value in expected.items():
        key = f"{path}.{field_name}" if path else field_name
        got = actual.get(field_name)
        if field_name not in actual:
            errors.append(f"{key} missing")
        elif isinstance(value, dict):
            errors.extend(differences(value, got, key))
        elif (field_name == "value" and expected.get("unit") in {"USD", "percent"}
              and type(value) in (int, float) and type(got) in (int, float)):
            # Only displayed primary/secondary values are rounded to hundredths.
            if abs(Decimal(str(value)) - Decimal(str(got))) > Decimal("0.005"):
                errors.append(f"{key} expected {value}, calculated {got}")
        elif value != got or (isinstance(value, bool) != isinstance(got, bool)):
            errors.append(f"{key} expected {value}, calculated {got}")
    return errors


def placement_key(m: DecisionMetrics) -> tuple[str, str]:
    return m.ad_variant_id, m.scope.scope_id


def compare_samples(dataset: Path) -> SampleComparison:
    store = EvidenceStore(dataset, dataset / "sample_marketing_requests.csv")
    worked = {plan.case_id: plan for plan in read_plans(dataset / "sample_output.csv")}
    report = SampleComparison()
    for request in store.marketing_requests():
        report.cases += 1
        plan = worked.pop(request.case_id, None)
        if plan is None:
            report.discrepancies.append(f"{request.case_id} missing worked plan")
            continue
        run = plan_case(request, store)
        _compare_allocations(plan, run, report)
        _compare_comparisons(plan, run.plan, report)
        eligible = {s.scope_id for s in run.evidence.scopes if s.eligible}
        actual = list(run.plan.decision_metrics_json)
        for row in plan.decision_metrics_json:
            report.worked_placements += 1
            key = placement_key(row)
            candidates = [(differences(row.model_dump(exclude_unset=True), m.model_dump()), index)
                          for index, m in enumerate(actual) if placement_key(m) == key]
            if candidates:
                errors, index = min(candidates, key=lambda pair: len(pair[0]))
                actual.pop(index)
            else:
                errors = ["missing placement"]
            report.matched_placements += not errors
            report.discrepancies.extend(f"{request.case_id} {key}: {error}" for error in errors)
        report.additional_deliveries += len(actual)
        report.additional_eligible_deliveries += sum(m.scope.scope_id in eligible for m in actual)
    report.discrepancies.extend(f"{case} missing request" for case in worked)
    return report


def _compare_comparisons(worked, calculated, report: SampleComparison) -> None:
    """Check identities and published feasibility fields with independent worked fixtures."""
    report.worked_comparisons += len(worked.comparisons_json)
    expected = [(row.status, row.comparison_id) for row in worked.comparisons_json]
    actual = [(row.status, row.comparison_id) for row in calculated.comparisons_json]
    before = len(report.comparison_discrepancies)
    if actual != expected:
        report.comparison_discrepancies.append(f"{worked.case_id} comparison identities {actual} differ from {expected}")
        return
    for exp, got in zip(worked.comparisons_json, calculated.comparisons_json):
        if exp.status == "analyzed":
            if exp.arms != got.arms:
                report.comparison_discrepancies.append(f"{worked.case_id} different completed arm IDs")
        else:
            fields = ("estimated_cost_usd", "available_for_test_usd", "fits_budget", "fits_deadline",
                      "sample_size_per_arm", "delivery_days", "reporting_days", "estimated_result_date")
            for name in fields:
                if getattr(exp, name) != getattr(got, name):
                    report.comparison_discrepancies.append(f"{worked.case_id} different {name}")
    report.matched_comparison_cases += len(report.comparison_discrepancies) == before


def _compare_allocations(worked, run, report: SampleComparison) -> None:
    expected = {(a.scope.scope_id, a.ad_variant_id): a.allocation_usd for a in worked.allocations_json}
    actual = {(a.scope.scope_id, a.ad_variant_id): a.allocation_usd for a in run.plan.allocations_json}
    report.worked_allocations += len(expected)
    report.matched_allocations += sum(actual.get(key) == amount for key, amount in expected.items())
    if expected == actual and worked.unallocated_budget_usd == run.plan.unallocated_budget_usd:
        report.matched_allocation_cases += 1
        return
    ledger = {(row.scope_id, row.ad_id): row for row in run.allocation.candidates}
    placements = []
    for key in sorted(set(expected) | set(actual)):
        if expected.get(key) == actual.get(key):
            continue
        placements.append({"scope_id": key[0], "ad_id": key[1], "worked_usd": expected.get(key, 0),
                           "calculated_usd": actual.get(key, 0),
                           "candidate": asdict(ledger[key]) if key in ledger else None})
    report.allocation_discrepancies.append({
        "case_id": worked.case_id,
        "worked_unallocated_usd": worked.unallocated_budget_usd,
        "calculated_unallocated_usd": run.plan.unallocated_budget_usd,
        "placements": placements,
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=REPO_ROOT / "dataset")
    result = compare_samples(parser.parse_args().dataset)
    print(json.dumps(asdict(result), indent=2))
    raise SystemExit(bool(result.discrepancies or result.allocation_discrepancies or result.comparison_discrepancies))
