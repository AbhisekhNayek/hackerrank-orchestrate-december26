"""Command-line entry point for schema-valid foundation runs and the Gemini smoke test."""

import argparse
import csv
import json
import sqlite3
import sys
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path

from pydantic import ValidationError

from agent import CaseRun, plan_case
from config import REPO_ROOT, ConfigError, Settings
from prompts import CONNECTIVITY
from providers.gemini import GeminiProvider
from tools.csv_io import CsvFormatError, atomic_text, write_plans
from tools.evidence import EvidenceStore


def smoke_gemini(settings: Settings) -> int:
    single_call = replace(settings, max_api_calls=min(1, settings.max_api_calls), max_attempts=1)
    provider = GeminiProvider(single_call, use_cache=False)
    try:
        result = provider.generate(CONNECTIVITY, {})
        print(json.dumps({"status": "ok" if result.value else result.reason, **provider.usage_summary()}))
    finally:
        provider.close()
    if result.value:
        return 0
    return 2 if result.reason in {"no_api_key", "call_limit"} else 1


def _check_write_paths(args: argparse.Namespace, settings: Settings) -> None:
    targets = [path.resolve() for path in (args.output, args.trace) if path is not None]
    if settings.mode == "gemini":
        targets.append(settings.cache_path.resolve())
    protected = [args.dataset.resolve(), (REPO_ROOT / "dataset").resolve()]
    inputs = {args.requests.resolve(), args.env_file.resolve(), (REPO_ROOT / ".env").resolve()}
    if any(target in inputs or any(target.is_relative_to(root) for root in protected) for target in targets):
        raise ConfigError("Output, trace, and cache paths must be separate from release inputs and local configuration")
    if len(targets) != len(set(targets)):
        raise ConfigError("Output, trace, and cache paths must be distinct")


def _case_trace(run: CaseRun) -> dict[str, object]:
    evidence = run.evidence
    states = []
    for name, results in (("success_event", evidence.success_outcomes), ("secondary_metric", evidence.requested_secondary)):
        for result in results:
            report = result.report
            states.append({
                "kind": name, "delivery_id": result.delivery_id, "status": result.status,
                "report_id": report.report_id if report else None,
                "reported_on": report.reported_on.isoformat() if report else None,
                "settles_on": report.settles_on.isoformat() if report and report.settles_on else None,
            })
    return {
        "case_id": run.plan.case_id,
        "as_of": evidence.request.as_of.isoformat(),
        "scope_ids": [scope.scope_id for scope in evidence.scopes],
        "delivery_ids": run.delivery_ids,
        "peer_delivery_ids": [row.delivery_id for row in evidence.peer_deliveries],
        "retrievals": [asdict(step) for step in evidence.retrievals],
        "report_states": states,
        "decision_metrics": [row.model_dump(exclude_unset=True) for row in run.metrics.placements],
        "case_calculations": [row.model_dump(exclude_unset=True) for row in run.metrics.case_calculations],
        "allocation_solver": run.allocation.solver,
        "allocation_candidates": [asdict(candidate) for candidate in run.allocation.candidates],
        "booking_options": run.allocation.booking_options,
        "intent_origin": run.intent.origin,
        "intent_status": run.intent.reason,
        "tasks": run.intent.value.tasks if run.intent.value else [],
    }


def run_plans(args: argparse.Namespace, settings: Settings) -> int:
    if args.mode is not None:
        settings = replace(settings, mode=args.mode)
    _check_write_paths(args, settings)
    evidence = EvidenceStore(args.dataset, args.requests)
    requests = evidence.marketing_requests(case_id=args.case_id)
    if not requests:
        raise CsvFormatError("No matching requests")

    provider = GeminiProvider(settings) if settings.mode == "gemini" else None
    try:
        cases = [plan_case(request, evidence, provider) for request in requests]
        plans = [case.plan for case in cases]
        if args.output is None:
            write_plans(sys.stdout, plans)
        else:
            with atomic_text(args.output) as handle:
                write_plans(handle, plans)
        if args.trace is not None:
            with atomic_text(args.trace) as handle:
                for case in cases:
                    handle.write(json.dumps(_case_trace(case), separators=(",", ":")) + "\n")
                if provider is not None:
                    handle.write(json.dumps({"usage": provider.usage_summary()}, separators=(",", ":")) + "\n")
        if provider is not None:
            fallback = Counter(case.intent.reason for case in cases if case.intent.reason)
            print(json.dumps({"usage": provider.usage_summary(), "fallback_reasons": fallback}), file=sys.stderr)
    finally:
        if provider is not None:
            provider.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=REPO_ROOT / ".env")
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan", help="generate evidence-backed campaign budget plans")
    plan.add_argument("--dataset", type=Path, default=REPO_ROOT / "dataset")
    plan.add_argument("--requests", type=Path, required=True)
    plan.add_argument("--case-id")
    plan.add_argument("--mode", choices=("offline", "gemini"))
    plan.add_argument("--output", type=Path)
    plan.add_argument("--trace", type=Path)
    commands.add_parser("smoke-gemini", help="validate Gemini connectivity with at most one generation")
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_environment(args.env_file)
        return smoke_gemini(settings) if args.command == "smoke-gemini" else run_plans(args, settings)
    except (ConfigError, CsvFormatError) as error:
        print(f"CampaignIQ: {error}", file=sys.stderr)
    except (OSError, ValidationError, csv.Error, sqlite3.Error) as error:
        print(f"CampaignIQ could not complete the requested operation ({type(error).__name__}).", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
