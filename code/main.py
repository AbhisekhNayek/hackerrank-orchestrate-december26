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
from prompts import CONNECTIVITY, MEDIA_CONNECTIVITY
from providers.base import BoundedProvider, MediaPart
from providers.cache import ResponseCache
from providers.gemini import GeminiProvider
from tools.creative_inspection import CreativeInspector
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


def smoke_media(settings: Settings) -> int:
    root = (REPO_ROOT / "dataset" / "media").resolve()
    paths = [p for p in root.rglob("*.jpg") if p.resolve().is_relative_to(root)]
    if not paths:
        raise ConfigError("No release image is available for the multimodal smoke test")
    path = min(paths, key=lambda p: (p.stat().st_size, p.as_posix()))
    single_call = replace(settings, max_api_calls=min(1, settings.max_api_calls), max_attempts=1)
    provider = GeminiProvider(single_call, use_cache=False, stop_on_quota=True)
    try:
        result = provider.generate(MEDIA_CONNECTIVITY, {}, media=(MediaPart("release image", "image/jpeg", path.read_bytes()),))
        print(json.dumps({"status": "ok" if result.value else result.reason,
                          "asset": path.relative_to(root.parent).as_posix(),
                          "observation": result.value.model_dump() if result.value else None,
                          **provider.usage_summary()}))
    finally:
        provider.close()
    return 0 if result.value else 2 if result.reason in {"no_api_key", "call_limit"} else 1


def _check_write_paths(args: argparse.Namespace, settings: Settings) -> None:
    targets = [path.resolve() for path in (args.output, args.trace) if path is not None]
    if settings.mode == "gemini":
        targets.append(settings.cache_path.resolve())
    protected = [args.dataset.resolve(), (REPO_ROOT / "dataset").resolve()]
    inputs = {args.requests.resolve(), args.env_file.resolve(), (REPO_ROOT / ".env").resolve()}
    if settings.mode != "gemini":
        inputs.add(settings.cache_path.resolve())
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
        "creative": run.creative.trace(),
        "intent_origin": run.intent.origin,
        "intent_status": run.intent.reason,
        "tasks": run.intent_spec.capabilities,
        "intent_spec": run.intent_spec.model_dump(mode="json", exclude_none=True),
        "comparisons": [record.model_dump(mode="json", exclude_unset=True) for record in run.plan.comparisons_json],
    }


def run_plans(args: argparse.Namespace, settings: Settings) -> int:
    if args.mode is not None:
        settings = replace(settings, mode=args.mode)
    _check_write_paths(args, settings)
    evidence = EvidenceStore(args.dataset, args.requests)
    requests = evidence.marketing_requests(case_id=args.case_id)
    if not requests:
        raise CsvFormatError("No matching requests")

    requested_calls = args.creative_calls + args.intent_calls
    if requested_calls and settings.mode != "gemini":
        raise ConfigError("A positive API budget requires Gemini mode")
    if requested_calls and (not args.creative_rpm or not args.creative_input_tokens):
        raise ConfigError("Live Gemini requests require a request pace and input token budget")
    cap = min(settings.max_api_calls, requested_calls)
    provider = None
    if settings.mode == "gemini" and cap and settings.api_key:
        creative_settings = replace(settings, max_api_calls=cap, max_attempts=1)
        provider = GeminiProvider(creative_settings, stop_on_quota=True, min_interval=60 / args.creative_rpm)
    intent_limit = min(args.intent_calls, args.creative_input_tokens // 2048)
    interpreter = BoundedProvider(provider, intent_limit, max_question_bytes=1400) if provider and intent_limit else None
    creative_provider = BoundedProvider(provider, args.creative_calls) if provider and args.creative_calls else None
    creative_tokens = args.creative_input_tokens - 2048 * intent_limit
    inspector = CreativeInspector(evidence.dataset, settings.model, ResponseCache(settings.cache_path), creative_provider,
                                  prepare=args.prepare_media, input_token_budget=creative_tokens)
    try:
        cases = [plan_case(request, evidence, interpreter, creative_inspector=inspector) for request in requests]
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
                if settings.mode == "gemini" or args.prepare_media:
                    usage = _creative_usage(inspector, provider, settings, cases)
                    handle.write(json.dumps({"usage": usage}, separators=(",", ":")) + "\n")
        if settings.mode == "gemini" or args.prepare_media:
            print(json.dumps({"usage": _creative_usage(inspector, provider, settings, cases)}), file=sys.stderr)
    finally:
        if provider is not None:
            provider.close()
    return 0


def _creative_usage(inspector: CreativeInspector, provider: GeminiProvider | None,
                    settings: Settings, cases: list[CaseRun]) -> dict:
    coverage = Counter(item.state for case in cases for item in case.creative.media)
    metrics = provider.usage_summary() if provider else {
        "provider": "gemini", "model": settings.model, "api_calls": 0, "cache_hits": 0,
        "calls_with_usage": 0, "calls_without_usage": 0, "failed_attempts": {}, "input_tokens": None,
        "output_tokens": None, "total_tokens": None,
    }
    return {**metrics, "coverage": coverage, "creative_observations": dict(inspector.counts),
            "intent_origins": dict(Counter(case.intent.origin for case in cases))}


def _nonnegative(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("Expected a nonnegative integer")
    return number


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
    plan.add_argument("--prepare-media", action="store_true", help="extract selected samples even without Gemini")
    plan.add_argument("--creative-calls", type=_nonnegative, default=0,
                      help="remaining Gemini requests available for creative analysis in this run")
    plan.add_argument("--intent-calls", type=_nonnegative, default=0,
                      help="limit for ambiguous intent requests after deterministic interpretation")
    plan.add_argument("--creative-rpm", "--gemini-rpm", type=_nonnegative, default=0,
                      help="available project requests per minute")
    plan.add_argument("--creative-input-tokens", type=_nonnegative, default=0,
                      help="conservative shared Gemini input token allowance for this run")
    commands.add_parser("smoke-gemini", help="validate Gemini connectivity with at most one generation")
    commands.add_parser("smoke-media", help="inspect one small release image with at most one generation")
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_environment(args.env_file)
        if args.command == "smoke-gemini":
            return smoke_gemini(settings)
        if args.command == "smoke-media":
            return smoke_media(settings)
        return run_plans(args, settings)
    except (ConfigError, CsvFormatError) as error:
        print(f"CampaignIQ: {error}", file=sys.stderr)
    except (OSError, ValidationError, csv.Error, sqlite3.Error) as error:
        print(f"CampaignIQ could not complete the requested operation ({type(error).__name__}).", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
