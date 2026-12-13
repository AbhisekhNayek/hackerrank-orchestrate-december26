"""Independently evaluate CampaignIQ CSV and JSONL artifacts against the release."""

import argparse
import csv
import hashlib
import json
import sqlite3
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from evaluation.audit import evaluate
from evaluation.contract import check_contract
from evaluation.reporting import evaluation_report, measured_usage, usage_report
from evaluation.sources import Release, TABLES
from schemas import CSV_COLUMNS, CampaignPlan, CampaignRequest


ROOT = Path(__file__).resolve().parents[2]
CODE_FILES = {"main.py", "agent.py", "schemas.py", "config.py", "requirements.txt", ".env.example", "README.md",
              "evaluation/main.py", "evaluation/evaluation.md", "evaluation/usage_report.md", "traces/scored.jsonl"}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _read_json(raw):
    return json.loads(raw, object_pairs_hook=_unique)


def read_requests(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        if tuple(reader.fieldnames or ()) != tuple(CampaignRequest.model_fields):
            raise ValueError("Request header does not match the release schema.")
        result = {}
        for row in reader:
            for optional in ("outcome_value_usd", "incentive_cost_usd"):
                row[optional] = row[optional] or None
            req = CampaignRequest.model_validate(row)
            if req.case_id in result:
                raise ValueError("Duplicate original case ID.")
            result[req.case_id] = req
        return result


def read_csv(path, errors):
    plans = {}
    if not path.is_file():
        return plans
    try:
        if b"\r" in path.read_bytes():
            errors.append("The submission CSV does not use LF exclusively.")
        with path.open(encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle, strict=True)
            if tuple(reader.fieldnames or ()) != CSV_COLUMNS:
                errors.append("The CSV header is not the exact published header.")
                return plans
            observed = set()
            for line, row in enumerate(reader, 2):
                case_id = row.get("case_id") or f"line {line}"
                if case_id in observed:
                    errors.append(f"Duplicate plan for {case_id}.")
                    continue
                observed.add(case_id)
                try:
                    if None in row or any(x is None for x in row.values()):
                        raise ValueError("Malformed CSV row")
                    for col in (*[name for name in CSV_COLUMNS if name.endswith("_json")], "unallocated_budget_usd"):
                        cell = row[col]
                        if col.endswith("_json") and any(c in cell for c in "\r\n"):
                            raise ValueError("Multiline JSON cell")
                        parsed = _read_json(cell)
                        if col.endswith("_json") and cell != json.dumps(parsed, ensure_ascii=False,
                                                                        separators=(",", ":"), allow_nan=False):
                            raise ValueError("Noncompact JSON cell")
                        row[col] = parsed
                    plans[case_id] = CampaignPlan.model_validate_json(json.dumps(row, allow_nan=False))
                except (TypeError, ValueError) as exc:
                    errors.append(f"Invalid CSV schema or JSON for {case_id} ({type(exc).__name__}).")
    except (OSError, UnicodeError, csv.Error) as exc:
        errors.append(f"CSV could not be read ({type(exc).__name__}).")
    return plans


def read_trace(path, errors):
    traces, summaries = {}, []
    if not path.is_file():
        return traces, {}
    try:
        with path.open(encoding="utf-8") as handle:
            for line, raw in enumerate(handle, 1):
                try:
                    entry = _read_json(raw)
                    if not isinstance(entry, dict):
                        raise ValueError("Trace row must be an object")
                    case = entry.get("case_id")
                    if case is None and isinstance(entry.get("usage"), dict) and isinstance(entry.get("inputs"), dict):
                        summaries.append((line, entry))
                    elif not isinstance(case, str) or not case:
                        raise ValueError("Missing case")
                    elif case in traces:
                        errors.append(f"Duplicate execution trace for {case}.")
                    else:
                        traces[case] = entry
                except ValueError:
                    errors.append(f"Invalid trace JSON or envelope on line {line}.")
    except (OSError, UnicodeError) as exc:
        errors.append(f"Trace could not be read ({type(exc).__name__}).")
    if len(summaries) != 1 or summaries[0][0] != len(traces) + 1:
        errors.append("The trace must have one run summary after the case records.")
    return traces, summaries[0][1] if len(summaries) == 1 else {}


def check_archive(path, trace):
    try:
        with ZipFile(path) as bundle:
            names = [n for n in bundle.namelist() if not n.endswith("/")]
            missing = CODE_FILES - set(names)
            errors = [f"Code archive is missing {name}." for name in sorted(missing)]
            if len(names) != len(set(names)):
                errors.append("Code archive repeats a filename.")
            forbidden_roots = {"dataset", ".git", ".venv", ".campaigniq-cache", "node_modules", "__pycache__"}
            for n in names:
                parts = set(n.replace("\\", "/").split("/"))
                if (parts & forbidden_roots or parts & {"..", ".env", "auth.json", "config.toml"}
                        or Path(n).suffix.lower() in {".zip", ".pem", ".key"}):
                    errors.append(f"Code archive contains an excluded path ({n}).")
            if (trace.is_file() and "traces/scored.jsonl" in names
                    and hashlib.sha256(bundle.read("traces/scored.jsonl")).digest() != hashlib.sha256(trace.read_bytes()).digest()):
                errors.append("Archived scored trace differs from the evaluated trace.")
            if bundle.testzip():
                errors.append("Code archive contains an unreadable member.")
            return errors
    except (OSError, BadZipFile, RuntimeError):
        return ["Code archive could not be read."]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=ROOT / "dataset")
    parser.add_argument("--requests", type=Path)
    parser.add_argument("--plans", type=Path)
    parser.add_argument("--trace", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--usage-report", type=Path)
    parser.add_argument("--code-zip", type=Path, help="also verify an assembled scored code archive")
    parser.add_argument("--sample", action="store_true")
    parser.add_argument("--contract-only", action="store_true")
    args = parser.parse_args()
    name = "sample" if args.sample else "scored"
    requests_file = args.requests or args.dataset / ("sample_marketing_requests.csv" if args.sample else "marketing_requests.csv")
    plan_file = args.plans or (ROOT / ".campaigniq-cache" / "sample.csv" if args.sample else ROOT / "output.csv")
    trace_file = args.trace or ROOT / "code" / "traces" / f"{name}.jsonl"
    report = args.report or (ROOT / ".campaigniq-cache" / "sample_evaluation.md" if args.sample
                             else ROOT / "code" / "evaluation" / "evaluation.md")
    usage = args.usage_report or (ROOT / ".campaigniq-cache" / "sample_usage_report.md" if args.sample
                                  else ROOT / "code" / "evaluation" / "usage_report.md")
    protected = [requests_file.resolve(), plan_file.resolve(), trace_file.resolve()]
    if (report.resolve() == usage.resolve() or any(p.resolve() in protected or p.resolve().is_relative_to(
            args.dataset.resolve()) for p in (report, usage))):
        parser.error("Report destinations must be separate from input files and the release dataset.")
    try:
        requests = read_requests(requests_file)
    except (OSError, ValueError, csv.Error) as exc:
        print(f"Could not load original requests ({type(exc).__name__}).")
        return 1
    errors = [f"Missing required plan file {plan_file.name}."] if not plan_file.is_file() else []
    plans = read_csv(plan_file, errors)
    if args.contract_only:
        errors.extend(check_contract(requests.values(), plans.values()))
        print("\n".join(errors) if errors else f"Contract checks passed for {len(plans)} cases.")
        return int(bool(errors))
    for f in (trace_file, args.dataset / "output_json.md", *(args.dataset / f"{t}.sqlite" for t in TABLES)):
        if not f.is_file():
            errors.append(f"Missing required file {f.name}.")
    if not (args.dataset / "campaign_briefs").is_dir() or not (args.dataset / "media").is_dir():
        errors.append("The release campaign briefs or media directory is missing.")
    for filename in sorted(CODE_FILES - {"evaluation/evaluation.md", "evaluation/usage_report.md", "traces/scored.jsonl"}):
        if not (ROOT / "code" / filename).is_file():
            errors.append(f"Missing required solution file {filename}.")
    if args.code_zip:
        errors.extend(check_archive(args.code_zip, trace_file))
    traces, summary = read_trace(trace_file, errors)
    request_payload = json.dumps([r.model_dump(mode="json") for r in requests.values()],
                                 sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    if summary.get("inputs", {}).get("request_version") != hashlib.sha256(request_payload.encode()).hexdigest():
        errors.append("The run summary request fingerprint does not match the original request CSV.")
    for records, label in ((plans, "plans"), (traces, "traces")):
        missing, unexpected = requests.keys() - records.keys(), records.keys() - requests.keys()
        if missing:
            errors.append(f"Missing {len(missing)} {label}; see case verdicts.")
        if unexpected:
            errors.append(f"Unexpected {label} for {', '.join(sorted(unexpected))}.")
    _, usage_errors = measured_usage(traces, summary)
    if usage_errors:
        errors.append("Run usage summary disagrees with per-case measurements for " + ", ".join(usage_errors) + ".")
    try:
        release = Release(args.dataset)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"Could not load original evidence ({type(exc).__name__}).")
        return 1
    audits = [evaluate(release.case(req), plans.get(key), traces.get(key), summary.get("run_key"))
              for key, req in requests.items()]
    evaluation_report(report, audits, errors, summary.get("run_key"), plan_file, trace_file, not args.sample)
    usage_report(usage, traces, summary, len(requests), errors, plan_file, trace_file)
    counts = {v: sum(a.verdict == v for a in audits) for v in ("PASS", "FAIL", "REVIEW")}
    print(f"{name}: {counts['PASS']} PASS, {counts['FAIL']} FAIL, {counts['REVIEW']} REVIEW, {len(errors)} submission errors.")
    for error in errors:
        print(error)
    return int(bool(errors or counts["FAIL"]))


if __name__ == "__main__":
    raise SystemExit(main())
