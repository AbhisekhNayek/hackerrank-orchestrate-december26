"""Render auditable verdict and measured-usage reports from run artifacts."""

import hashlib
from collections import Counter
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile


TOKEN_NAMES = ("input_tokens", "output_tokens", "total_tokens", "cached_input_tokens", "thinking_tokens")
USAGE_COUNTERS = ("api_calls", "cache_hits", "calls_with_usage", "calls_without_usage")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def findings(items):
    return " ".join(f"**{i.code}** {escape(i.detail)} {ids(i.ids)}".strip() for i in items) or "—"


def ids(values):
    return " ".join(f"<code>{escape(i)}</code>" for i in values)


def escape(value):
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "&#124;").replace("\n", " ")


def write(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        f.write(content.encode("utf-8"))
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def evaluation_report(path, audits, errors, run_key, plans, trace, scored):
    verdicts = Counter(a.verdict for a in audits)
    failures = Counter(i.code for a in audits for i in a.failures)
    limits = Counter(i.code for a in audits for i in a.limitations)
    lines = [
        "# CampaignIQ independent evaluation",
        "",
        f"{'Scored' if scored else 'Sample'} run <code>{run_key or 'unavailable'}</code>.",
        f"Evaluated **{len(audits)}** original requests. **{verdicts['PASS']} PASS**, **{verdicts['FAIL']} FAIL**, "
        f"**{verdicts['REVIEW']} REVIEW**. Submission-level errors **{len(errors)}**.",
        "",
        f"- CSV SHA-256 <code>{sha(plans) if plans.is_file() else 'unavailable'}</code>",
        f"- Trace SHA-256 <code>{sha(trace) if trace.is_file() else 'unavailable'}</code>",
        "- Checks read the original SQLite tables, request CSV and asset catalog. The planner's internal verdict is ignored.",
        "- PASS indicates that the implemented deterministic checks found no issue. REVIEW indicates a specific evidence "
        "or verification gap without a confirmed rule violation. FAIL indicates an observed violation.",
        "- Natural-language relevance, unsupported paraphrased claims, visual/audio content and complex portfolio optimality "
        "receive only the checks documented below. Human review remains necessary for claims that exceed these checks.",
        "- No Gemini semantic evaluation was performed. No official leaderboard score is inferred.",
        "",
        "## Submission checks",
        "",
        *(f"- {escape(item)}" for item in (errors or ["Required run files and case coverage passed. Archive assembly and upload are separate."])),
        "",
        "## Findings by check",
        "",
        "| Check | Failed findings | Review findings |",
        "| --- | ---: | ---: |",
        *[f"| {k} | {failures[k]} | {limits[k]} |" for k in sorted(failures.keys() | limits.keys())],
        "",
        "## Case verdicts",
        "",
        "| Case ID | Verdict | Failed checks and reasons | Limitations and reasons | Verified source examples |",
        "| --- | --- | --- | --- | --- |",
    ]
    for a in audits:
        relevant = [x for x in sorted(a.sources) if x.startswith(
            ("campaign_briefs/", "ad-limit_", "ab-test_", "outcome-report_", "secondary-report_", "video-segment_"))]
        lines.append(f"| {ids([a.source.request.case_id])} | **{a.verdict}** | {findings(a.failures)} "
                     f"| {findings(a.limitations)} | {ids(relevant[:10]) or '—'} |")
    write(path, "\n".join(lines) + "\n")


def sum_field(rows, name):
    values = [r[name] for r in rows if r.get(name) is not None]
    return sum(values) if values else None


def measured_usage(traces, summary):
    run = summary.get("usage", {})
    rows = [t.get("model_usage", {}) for t in traces.values()]
    result = {k: sum_field(rows, k) for k in (*USAGE_COUNTERS, *TOKEN_NAMES)}
    result["creative_cache_hits"] = sum_field(list(traces.values()), "creative_cache_hits")
    result["intent_origins"] = dict(Counter(t.get("intent_origin", "unknown") for t in traces.values()))
    result["failed_attempts"] = dict(sum((Counter(r.get("failed_attempts", {})) for r in rows), Counter()))
    result.update({k: run.get(k) for k in ("provider", "model", "unaccounted_model_dispatches", "reserved_model_dispatches")})
    mismatches = [k for k in (*USAGE_COUNTERS, *TOKEN_NAMES, "creative_cache_hits", "intent_origins", "failed_attempts")
                  if k not in run or run[k] != result[k]]
    if any(not set(USAGE_COUNTERS).issubset(row) for row in rows):
        mismatches.append("missing per-case counters")
    if run.get("unaccounted_model_dispatches") is None:
        mismatches.append("missing dispatch reconciliation")
    return result, mismatches


def usage_report(path, traces, summary, requested, errors, plans, trace):
    usage, mismatches = measured_usage(traces, summary)
    count = len(traces)
    calls = usage["api_calls"]
    unaccounted = usage["unaccounted_model_dispatches"]
    complete = count == requested and not mismatches and not errors and unaccounted == 0
    zero = calls == 0 and complete
    observed = usage["total_tokens"]
    totals = (f"{observed:,} reported" if observed is not None else
              "0 incurred (no dispatches)" if zero else "Unavailable")
    avg = (f"{Decimal(observed) / count:.4f}" if observed is not None and complete and count
           and usage["calls_with_usage"] == calls else "0 (no dispatches)" if zero else "Unavailable")
    mode = summary.get("inputs", {}).get("mode", "unavailable")
    cost = "USD 0.00" if zero else "Unavailable"
    lines = [
        "# CampaignIQ run usage",
        "",
        f"Run <code>{summary.get('run_key', 'unavailable')}</code> | Mode **{mode}** | {count} of {requested} requests traced.",
        f"Output SHA-256 <code>{sha(plans) if plans.is_file() else 'unavailable'}</code>.",
        f"Trace SHA-256 <code>{sha(trace) if trace.is_file() else 'unavailable'}</code>.",
        "",
        "| Measure | Run measurement |",
        "| --- | --- |",
        f"| Configured provider | {usage['provider'] or 'Unavailable'} |",
        f"| Configured model | {usage['model'] or 'Unavailable'} |",
        f"| Provider/model actually called | {'None' if zero else (str(usage['provider']) + ' / ' + str(usage['model'])) if calls else 'Unavailable'} |",
        f"| Model calls recorded | {calls if calls is not None else 'Unavailable'} |",
        f"| Calls with / without usage metadata | {usage['calls_with_usage']} / {usage['calls_without_usage']} |",
        f"| Unaccounted dispatches | {unaccounted if unaccounted is not None else 'Unavailable'} |",
        *[f"| {label} | {usage[key] if usage[key] is not None else ('0 incurred; no provider metadata' if zero else 'Unavailable')} |"
          for label, key in (("Input tokens", "input_tokens"), ("Output tokens", "output_tokens"),
                             ("Cached-input tokens", "cached_input_tokens"), ("Thinking tokens", "thinking_tokens"))],
        f"| Total tokens | {totals} |",
        f"| Average total tokens per request | {avg} |",
        f"| Provider response cache hits | {usage['cache_hits']} |",
        f"| Creative observation cache hits | {usage['creative_cache_hits']} |",
        f"| Deterministic intent fallbacks | {usage['intent_origins'].get('fallback', 0)} |",
        f"| Provider failures by type | {usage['failed_attempts'] or 'None recorded'} |",
        f"| Estimated free-tier cost, total / per request | {cost} / {cost} |",
        f"| Equivalent paid API pricing, total / per request | {cost} / {cost} |",
        "",
    ]
    if zero:
        lines.append("Both pricing estimates are zero because the run recorded no provider dispatches. "
                     "The provider supplied no token payloads. Resumed cases retain their original per-case measurements.")
    else:
        lines.append("A billable estimate requires verified tier, effective rates and complete model usage with any relevant "
                     "modality and cached or thinking-token breakdown. The trace alone does not establish the billing tier.")
    if mismatches or errors:
        lines.append("\nArtifact or usage reconciliation issues. " + ", ".join(mismatches or ["See submission checks."]))
    write(path, "\n".join(lines) + "\n")
