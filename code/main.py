"""Run CampaignIQ planning or an optional Gemini smoke test."""

import argparse
import csv
import json
import re
import sqlite3
import sys
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path

from pydantic import ValidationError

from agent import CaseRun, plan_case
from config import REPO_ROOT, ConfigError, Settings
from engine.plan_validation import PlanError
from evaluation.contract import check_contract
from prompts import CONNECTIVITY, MEDIA_CONNECTIVITY
from providers.base import BoundedProvider, MediaPart
from providers.cache import ResponseCache, canonical_json
from providers.gemini import GeminiProvider
from tools.creative_inspection import CreativeInspector
from tools.checkpoints import Checkpoints, CompletedCase, document_hash, evidence_version, planner_version, response_version
from tools.csv_io import CsvFormatError, atomic_text, write_plans
from tools.evidence import EvidenceStore
from tools.run_usage import combine_usage, usage_delta, usage_snapshot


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
    targets = [path.resolve() for path in (args.output, args.trace, args.checkpoint) if path is not None]
    if settings.mode == "gemini":
        targets.append(settings.cache_path.resolve())
    protected = [args.dataset.resolve(), (REPO_ROOT / "dataset").resolve()]
    inputs = {args.requests.resolve(), args.env_file.resolve(), (REPO_ROOT / ".env").resolve()}
    if settings.mode != "gemini":
        inputs.add(settings.cache_path.resolve())
    if any(target in inputs or any(target.is_relative_to(root) for root in protected) for target in targets):
        raise ConfigError("Output, trace, and checkpoint paths must be separate from release inputs and local configuration")
    if len(targets) != len(set(targets)):
        raise ConfigError("Output, trace, checkpoint, and response cache paths must be distinct")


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
        "request": evidence.request.model_dump(mode="json", exclude={"question"}),
        "request_sha256": document_hash(evidence.request.model_dump(mode="json")),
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
        "validation": {"status": "passed", "verified_source_ids": list(run.verified_source_ids)},
        "final_plan": run.plan.model_dump(mode="json", exclude_unset=True),
    }


def _inputs_and_destinations(args: argparse.Namespace):
    scored = args.dataset / "marketing_requests.csv"
    samples = args.dataset / "sample_marketing_requests.csv"
    explicit_requests = args.requests is not None
    args.requests = args.requests or (samples if args.sample else scored)
    evidence = EvidenceStore(args.dataset, args.requests)
    requests = evidence.marketing_requests(case_id=args.case_id)
    if not requests and args.case_id and not args.sample and not explicit_requests and samples.is_file():
        args.requests = samples
        evidence = EvidenceStore(args.dataset, samples)
        requests = evidence.marketing_requests(case_id=args.case_id)
    if not requests:
        raise CsvFormatError("No matching requests")

    complete_scored_run = (not args.case_id and args.requests.resolve() == scored.resolve()
                           and args.dataset.resolve() == (REPO_ROOT / "dataset").resolve() and not args.sample)
    if args.case_id:
        name = args.case_id if re.fullmatch(r"case_[A-Za-z0-9_-]+", args.case_id) else f"case-{document_hash(args.case_id)[:16]}"
    elif complete_scored_run:
        name = "scored"
    elif args.requests.resolve() == samples.resolve() or args.sample:
        name = "sample"
    else:
        name = "custom-" + document_hash(str(args.requests.resolve()))[:12]
    legacy_stdout = args.command == "plan" and explicit_requests and args.output is None
    official_output = REPO_ROOT / "output.csv"
    if not args.stdout and not legacy_stdout and args.output is None:
        args.output = official_output if complete_scored_run else REPO_ROOT / ".campaigniq-cache" / f"{name}.csv"
    if args.output and args.output.resolve() == official_output.resolve() and not complete_scored_run:
        raise ConfigError("Root output.csv is reserved for a complete scored run")
    args.trace = args.trace or REPO_ROOT / "code" / "traces" / f"{name}.jsonl"
    return evidence, requests


def run_plans(args: argparse.Namespace, settings: Settings) -> int:
    mode = "offline" if args.offline else args.mode or settings.mode
    settings = replace(settings, mode=mode)
    evidence, requests = _inputs_and_destinations(args)
    _check_write_paths(args, settings)

    requested_calls = args.creative_calls + args.intent_calls
    if requested_calls and settings.mode != "gemini":
        raise ConfigError("A positive API budget requires Gemini mode")
    if requested_calls and (not args.creative_rpm or not args.creative_input_tokens):
        raise ConfigError("Live Gemini requests require a request pace and input token budget")
    cap = min(settings.max_api_calls, requested_calls)
    live = bool(settings.mode == "gemini" and cap and settings.api_key)
    input_ids = {
        "schema": "campaigniq-checkpoint-v1",
        "planner_version": planner_version(REPO_ROOT / "code"),
        "evidence_version": evidence_version(evidence.dataset),
        "request_version": document_hash([r.model_dump(mode="json") for r in requests]),
        "requests_name": args.requests.name,
        "response_cache_version": None if live else response_version(settings.cache_path),
        "mode": settings.mode,
        "model": settings.model,
        "live": live,
        "rpm": args.creative_rpm,
        "call_cap": cap,
        "intent_calls": args.intent_calls,
        "creative_calls": args.creative_calls,
        "input_tokens": args.creative_input_tokens,
        "timeout": settings.timeout_seconds,
        "prepare_media": args.prepare_media,
    }
    run_key = document_hash(input_ids)
    with Checkpoints(args.checkpoint, run_key) as checkpoints:
        cases, usage = _run_cases(args, settings, evidence, requests, checkpoints, cap, live)
        plans = [case.plan for case in cases]
        if errors := check_contract(requests, plans):
            raise PlanError(errors[0])
        current = evidence.marketing_requests(case_id=args.case_id)
        if (input_ids["evidence_version"] != evidence_version(evidence.dataset) or
                input_ids["planner_version"] != planner_version(REPO_ROOT / "code") or
                input_ids["request_version"] != document_hash([r.model_dump(mode="json") for r in current]) or
                (not live and input_ids["response_cache_version"] != response_version(settings.cache_path))):
            raise PlanError("Run inputs changed during planning. Rerun with the current inputs.")
        with atomic_text(args.trace) as handle:
            for case in cases:
                handle.write(canonical_json({**case.trace, "resumed": case.resumed}) + "\n")
            handle.write(canonical_json({"run_key": run_key, "inputs": input_ids, "usage": usage}) + "\n")
        if args.output is None:
            write_plans(sys.stdout, plans)
        else:
            with atomic_text(args.output) as handle:
                write_plans(handle, plans)
    print(json.dumps({"cases": len(plans), "resumed": usage["resumed_cases"], "api_calls": usage["api_calls"],
                      "output": str(args.output) if args.output else "stdout", "trace": str(args.trace)}), file=sys.stderr)
    return 0


def _run_cases(args, settings, evidence, requests, checkpoints, cap, live) -> tuple[list[CompletedCase], dict]:
    prior = [checkpoints.lookup(request) for request in requests]
    used = Counter()
    for case in prior:
        if case is not None:
            used.update(case.trace["model_budget_used"])
    provider = None
    if live:
        creative_settings = replace(settings, max_api_calls=cap, max_attempts=1)
        provider = GeminiProvider(creative_settings, stop_on_quota=True, min_interval=60 / args.creative_rpm,
                                  reserve_call=lambda: checkpoints.reserve_dispatch(cap))
    intent_limit = min(args.intent_calls, args.creative_input_tokens // 2048)
    intent_remaining = max(0, intent_limit - used["intent_requests"])
    creative_remaining = max(0, args.creative_calls - used["creative_requests"])
    interpreter = BoundedProvider(provider, intent_remaining, max_question_bytes=1400) if provider and intent_remaining else None
    creative_provider = BoundedProvider(provider, creative_remaining) if provider and creative_remaining else None
    creative_tokens = max(0, args.creative_input_tokens - 2048 * intent_limit - used["creative_input_allowance"])
    inspector = CreativeInspector(evidence.dataset, settings.model, ResponseCache(settings.cache_path), creative_provider,
                                  prepare=args.prepare_media, input_token_budget=creative_tokens)

    def budgets() -> dict:
        return {"creative_requests": creative_provider.remaining if creative_provider else 0,
                "intent_requests": interpreter.remaining if interpreter else 0,
                "creative_input_allowance": inspector.input_token_budget}

    cases = []
    try:
        for request, cached in zip(requests, prior, strict=True):
            if cached is not None:
                cases.append(cached)
                continue
            before, remaining_before = usage_snapshot(provider), budgets()
            hits_before = inspector.counts["creative_cache_hits"]
            run = plan_case(request, evidence, interpreter, creative_inspector=inspector)
            after, remaining_after = usage_snapshot(provider), budgets()
            trace = _case_trace(run)
            trace.update(run_key=checkpoints.run_key, model_usage=usage_delta(before, after),
                         creative_cache_hits=inspector.counts["creative_cache_hits"] - hits_before,
                         model_budget_used={key: remaining_before[key] - remaining_after[key] for key in remaining_before})
            case = CompletedCase(run.plan, trace)
            checkpoints.save(case)
            cases.append(case)
        usage = combine_usage(case.trace["model_usage"] for case in cases)
        usage.update(provider="gemini", model=settings.model,
                     resumed_cases=sum(c.resumed for c in cases),
                     creative_cache_hits=sum(c.trace["creative_cache_hits"] for c in cases),
                     reserved_model_dispatches=checkpoints.dispatches(),
                     unaccounted_model_dispatches=max(0, checkpoints.dispatches() - usage["api_calls"]),
                     coverage=dict(Counter(item["state"] for c in cases for item in c.trace["creative"]["media"])),
                     intent_origins=dict(Counter(c.trace["intent_origin"] for c in cases)))
        return cases, usage
    finally:
        if provider is not None:
            provider.close()


def _nonnegative(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("Expected a nonnegative integer")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", choices=("plan", "smoke-gemini", "smoke-media"),
                        help="defaults to a scored planning run")
    parser.add_argument("--env-file", type=Path, default=REPO_ROOT / ".env")
    parser.add_argument("--dataset", type=Path, default=REPO_ROOT / "dataset")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--requests", type=Path)
    inputs.add_argument("--sample", action="store_true", help="run the sample requests to a separate CSV")
    parser.add_argument("--case-id", help="run one request and keep its output separate from the scored CSV")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mode", choices=("offline", "gemini"))
    mode.add_argument("--offline", action="store_true", help="force planning without live model calls")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--output", type=Path)
    output.add_argument("--stdout", action="store_true", help="write the validated CSV to standard output")
    parser.add_argument("--trace", type=Path)
    parser.add_argument("--checkpoint", type=Path, default=REPO_ROOT / ".campaigniq-cache" / "planning.sqlite",
                        help="SQLite checkpoint file for resuming an interrupted batch")
    parser.add_argument("--prepare-media", action="store_true", help="extract selected samples even without Gemini")
    parser.add_argument("--creative-calls", type=_nonnegative, default=0,
                        help="remaining Gemini requests available for creative analysis in this run")
    parser.add_argument("--intent-calls", type=_nonnegative, default=0,
                        help="limit for ambiguous intent requests after deterministic interpretation")
    parser.add_argument("--creative-rpm", "--gemini-rpm", type=_nonnegative, default=0,
                        help="available project requests per minute")
    parser.add_argument("--creative-input-tokens", type=_nonnegative, default=0,
                        help="conservative shared Gemini input token allowance for this run")
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_environment(args.env_file)
        if args.command == "smoke-gemini":
            return smoke_gemini(settings)
        if args.command == "smoke-media":
            return smoke_media(settings)
        return run_plans(args, settings)
    except KeyboardInterrupt:
        print("CampaignIQ interrupted. Completed cases are saved. Rerun the same command to resume.", file=sys.stderr)
        return 130
    except (ConfigError, CsvFormatError, PlanError) as error:
        print(f"CampaignIQ: {error}", file=sys.stderr)
    except (OSError, ValidationError, csv.Error, sqlite3.Error) as error:
        print(f"CampaignIQ could not complete the requested operation ({type(error).__name__}).", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
