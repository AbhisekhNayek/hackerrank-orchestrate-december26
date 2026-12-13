"""Evaluate an exported plan and trace without calling the planner."""

import hashlib
import json
import re
import shutil
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache

from evaluation.allocations import check_allocations, check_portfolio_metric
from evaluation.comparisons import can_pool, check_comparisons, check_slot_metric
from evaluation.metrics import check_guardrail, check_primary, check_scenario, equal, guardrail, historical, money
from schemas import CampaignPlan, Metric, SecondaryMetric


@lru_cache(maxsize=128)
def video_duration_ms(path):
    executable = shutil.which("ffmpeg")
    if not executable:
        try:
            from imageio_ffmpeg import get_ffmpeg_exe
            executable = get_ffmpeg_exe()
        except (ImportError, RuntimeError):
            return None
    try:
        probe = subprocess.run([executable, "-hide_banner", "-i", str(path)], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"Duration: (\d+):(\d\d):(\d\d)\.(\d+)", probe.stderr)
    if match:
        h, m, s, fraction = match.groups()
        return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(fraction[:3].ljust(3, "0"))
    return None


@dataclass(frozen=True)
class Finding:
    code: str
    detail: str
    ids: tuple[str, ...]


@dataclass
class CaseAudit:
    source: object
    failures: list[Finding] = field(default_factory=list)
    limitations: list[Finding] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)

    @property
    def verdict(self):
        return "FAIL" if self.failures else ("REVIEW" if self.limitations else "PASS")

    def fail(self, code, detail, *ids):
        issue = Finding(code, detail, tuple(sorted({i for i in ids if isinstance(i, str)})))
        if issue not in self.failures:
            self.failures.append(issue)

    def review(self, code, detail, *ids):
        issue = Finding(code, detail, tuple(sorted({i for i in ids if isinstance(i, str)})))
        if issue not in self.limitations:
            self.limitations.append(issue)

    def citations(self, ids):
        if not all(isinstance(sid, str) for sid in ids):
            self.fail("invalid_source", "Source identifier is not a string.")
        for sid in {item for item in ids if isinstance(item, str)}:
            problem = self.source.source_error(sid)
            if problem:
                self.fail(problem, f"{sid} is outside the request's applicable release evidence.", sid)
            else:
                self.sources.add(sid)

    def scenario(self, metric, ids=()):
        if metric.name == "test_readout_slack":
            check_slot_metric(self, metric)
        elif metric.name == "signed_booking_outcomes":
            check_portfolio_metric(self, metric)
        else:
            check_scenario(self, metric, ids)

    def placement(self, row):
        source, req = self.source, self.source.request
        ids = row.delivery_ids
        for m in (row.primary, row.secondary, *row.additional_metrics):
            self.citations(m.source_ids)
        self.citations([row.ad_variant_id, row.scope.scope_id, *ids])
        if not ids or len(ids) != len(set(ids)) or not all(d in source.deliveries for d in ids):
            self.fail("metric_cohort", "Decision metrics need distinct cutoff-visible client deliveries.", *ids)
            return
        for delivery in ids:
            r = source.deliveries[delivery]
            if (r["ad_id"], r["scope_id"]) != (row.ad_variant_id, row.scope.scope_id):
                self.fail("metric_cohort", "The delivery does not match the reported ad/scope pair.", delivery)
                return
        if len(ids) > 1 and not any(set(ids) == {d["delivery_id"] for d in members} and can_pool(source, members)
                                   for arms in source.comparisons.values() for members in arms.values()):
            self.fail("metric_cohort", "Decision metrics pool deliveries without a comparable disjoint cohort.", *ids)
        h = historical(source, ids)
        if not equal(row.spend_usd, h.spend) or row.qualifying_outcomes != (h.count if h.state == "confirmed" else None):
            self.fail("delivery_totals", f"Expected {h.spend} USD in media and {h.count} qualifying outcomes ({h.state}).",
                      *ids, *h.outcome_ids)
        if row.primary.name != req.objective:
            self.fail("primary_objective", f"The case requires {req.objective}, found {row.primary.name}.", *ids)
        elif row.primary.status == "projected":
            self.scenario(row.primary, ids)
        else:
            check_primary(self.fail, row.primary, h)
        check_guardrail(self.fail, row.secondary, guardrail(source, ids),
                        req.secondary_metric, req.secondary_operator, req.secondary_limit_pct)

    def trace(self, trace, expected_run, plan):
        source, req = self.source, self.source.request
        doc = req.model_dump(mode="json")
        payload = json.dumps(doc, separators=(",", ":"), sort_keys=True, ensure_ascii=False, allow_nan=False)
        if (trace.get("as_of") != source.cutoff or trace.get("request_sha256") != hashlib.sha256(payload.encode()).hexdigest()
                or trace.get("request") != {k: v for k, v in doc.items() if k != "question"}):
            self.fail("trace_request", "Trace cutoff or request fingerprint disagrees with the released request.", req.case_id)
        if not expected_run or trace.get("run_key") != expected_run:
            self.fail("trace_run", "Case trace does not belong to the declared run.", req.case_id)
        try:
            traced = CampaignPlan.model_validate_json(json.dumps(trace.get("final_plan"), allow_nan=False))
        except ValueError:
            traced = None
        if traced != plan:
            self.fail("trace_output", "The traced final plan differs from the submitted CSV row.", req.case_id)
        expected_scopes = {r["scope_id"] for r in source.release.by_case[req.case_id]}
        if Counter(trace.get("delivery_ids", [])) != Counter(source.deliveries.keys()):
            self.fail("trace_deliveries", "Trace does not cover precisely the cutoff-visible client deliveries.",
                      *source.deliveries)
        if Counter(trace.get("scope_ids", [])) != Counter(expected_scopes):
            self.fail("trace_scopes", "Trace does not cover the original request's scopes.", *expected_scopes)
        self.citations([*trace.get("delivery_ids", []), *trace.get("peer_delivery_ids", []), *trace.get("scope_ids", [])])
        self.citations(trace.get("validation", {}).get("verified_source_ids", []))
        found_brief = False
        for step in trace.get("retrievals", []):
            params, tool = step.get("parameters", {}), step.get("tool")
            if (params.get("as_of") != source.cutoff or params.get("case_id") != req.case_id
                    or params.get("campaign_id") != req.campaign_id):
                self.fail("trace_cutoff", f"Retrieval {tool} does not use the original cutoff and case.", req.case_id)
            if tool == "campaign_brief" and params.get("path") == source.brief:
                found_brief = True
            retrieved = step.get("retrieved_source_ids", [])
            self.citations(retrieved)
            selected = step.get("selected_source_ids", [])
            self.citations(selected)
            if not set(selected) <= set(retrieved):
                self.fail("trace_snapshot", "Selected records were absent from the retrieved evidence.", *selected)
            self.citations(params.get("delivery_ids", []))
            for sid in selected:
                entries = source.release.index.get(sid)
                if not entries:
                    continue
                table, row = entries[0]
                chosen = row
                if tool == "outcome_reports" and table == "outcome_reports":
                    chosen = source.outcome(row["delivery_id"], row["event"], row["stage"])
                if tool == "secondary_reports" and table == "secondary_reports":
                    chosen = source.guardrail(row["delivery_id"], row["metric"])
                if tool == "ad_limits" and table == "ad_limits":
                    chosen = source.limit(row["ad_id"], row["scope_id"])
                if row != chosen:
                    self.fail("trace_snapshot", "Retrieval selected a superseded or inapplicable snapshot.", sid,
                              (chosen or {}).get("report_id", (chosen or {}).get("limit_id")))
        states = trace.get("report_states", [])
        expected = {(d, k) for d in source.deliveries for k in ("success_event", "secondary_metric")}
        seen = Counter((r.get("delivery_id"), r.get("kind")) for r in states)
        if seen != Counter(expected):
            self.fail("report_maturity", "Trace does not cover both report types once per client delivery.", req.case_id)
        for item in states:
            delivery, kind = item.get("delivery_id"), item.get("kind")
            if delivery not in source.deliveries or kind not in {"success_event", "secondary_metric"}:
                continue
            row = (source.outcome(delivery) if kind == "success_event" else source.guardrail(delivery)) or {}
            if any(item.get(k) != row.get(k) for k in ("report_id", "reported_on", "settles_on")):
                self.fail("trace_snapshot", "The tracked maturity record does not match the latest applicable snapshot.",
                          delivery, item.get("report_id"), row.get("report_id"))
            if item.get("status") == "confirmed" and (not row or row.get("count", row.get("numerator")) is None
                    or row.get("settles_on") and row["settles_on"] > source.cutoff):
                self.fail("report_maturity", "Trace confirms a missing or still unsettled report.", delivery, row.get("report_id"))
        if not found_brief:
            self.fail("campaign_brief", "The matching campaign brief was not retrieved.", source.brief)
        ledger = trace.get("allocation_candidates", [])
        expected_candidates = {(r["ad_id"], r["scope_id"]) for r in source.deliveries.values()}
        candidates = Counter((c.get("ad_id"), c.get("scope_id")) for c in ledger)
        if any(candidates[pair] != 1 for pair in expected_candidates):
            self.fail("trace_candidates", "A client candidate is missing or duplicated in the constraint ledger.", req.case_id)
        for c in ledger:
            self.citations(c.get("source_ids", []))
            if c.get("allocation_cents") and (not c.get("eligible") or c.get("reasons")):
                self.fail("trace_allocation", "A funded placement is excluded in the constraint ledger.",
                          c.get("ad_id"), c.get("scope_id"))
        for c in trace.get("case_calculations", []):
            self.citations(c.get("source_ids", []))

    def creative(self, plan, trace):
        source = self.source
        creative = trace.get("creative", {})
        inspected = {}
        unavailable = set()
        for row in creative.get("copy", []):
            ad = row.get("ad_id")
            self.citations([ad])
            catalog = source.release.ads.get(ad)
            if not catalog:
                continue
            if (row.get("copy") or "") != (catalog["ad_copy"] or "") or (row.get("cta") or "") != (catalog["cta"] or ""):
                self.fail("creative_copy", "Inspected copy or CTA differs from the ad catalog.", ad)
            copy = catalog["ad_copy"] or ""
            observations = [row.get("opening_line"), *row.get("claims", []), *row.get("offer_phrases", []),
                            *row.get("product_messages", [])]
            if any(text and text not in copy for text in observations):
                self.fail("creative_copy", "A recorded verbatim copy observation is absent from the catalog.", ad)
        for item in creative.get("media", []):
            target = item.get("target", {})
            ad, path = target.get("ad_id"), target.get("media_path")
            self.citations([ad, path, *target.get("delivery_ids", [])])
            if ad not in source.release.media.get(path, ()):
                self.fail("creative_asset", "The media path does not belong to the traced ad.", ad, path)
                continue
            if any(source.release.deliveries.get(d, {}).get("ad_id") != ad for d in target.get("delivery_ids", [])):
                self.fail("creative_asset", "The media inspection uses a different delivery's ad.", ad, path)
            digest = item.get("digest")
            if digest or item.get("state") == "inspected":
                file = source.release.directory / path
                if not file.is_file() or digest != hashlib.sha256(file.read_bytes()).hexdigest():
                    self.fail("creative_asset", "Asset bytes do not match the inspection digest.", ad, path)
                    continue
            parts = (item.get("observation") or {}).get("parts", [])
            if item.get("state") != "inspected" or not parts:
                unavailable.add(path)
                if parts or item.get("state") == "inspected":
                    self.fail("creative_asset", "Media inspection state and recorded observations disagree.", ad, path)
                continue
            manifest = {(p.get("modality"), p.get("timestamp_ms"), tuple(p.get("audio_window_ms") or ()))
                        for p in item.get("prepared", [])}
            window = target.get("profile", {}).get("window_ms")
            duration = None
            if any(p.get("modality") in {"frame", "audio"} for p in parts):
                duration = video_duration_ms(source.release.directory / path)
                if duration is None:
                    self.review("creative_timestamp", "The linked original video's duration could not be verified.", ad, path)
            for part in parts:
                timestamp = part.get("timestamp_ms")
                audio = tuple(part.get("audio_window_ms") or ())
                mode = part.get("modality")
                if ((mode, timestamp, audio) not in manifest or timestamp is not None and (
                    timestamp < 0 or duration is not None and timestamp > duration
                    or window and not window[0] <= timestamp <= window[1])
                    or audio and (len(audio) != 2 or not 0 <= audio[0] < audio[1]
                                  or duration is not None and audio[1] > duration
                                  or window and not window[0] <= audio[0] < audio[1] <= window[1])):
                    self.fail("creative_timestamp", "The observation is outside its original-video inspection manifest.", ad, path)
                else:
                    inspected.setdefault((ad, path), set()).update((timestamp,) if timestamp is not None else audio)
        for rec in plan.creative_recommendations_json:
            if rec.ad_variant_id:
                self.citations([rec.ad_variant_id])
            if rec.source_id:
                self.citations([rec.source_id])
            reference = rec.reference or ""
            times = list(re.finditer(r"\b(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\b", reference))
            paths = [(ad, path) for ad, path in inspected if (ad == rec.ad_variant_id or rec.ad_variant_id is None)
                     and (path == rec.source_id or not rec.source_id or rec.source_id == ad)]
            if rec.source_id in source.release.media and not paths:
                self.fail("unsupported_creative", "The recommendation cites visual evidence without a matching inspection.",
                          rec.ad_variant_id, rec.source_id)
            if times:
                samples = set().union(*(inspected[k] for k in paths))
                for match in times:
                    stamp = (int(match[1]) * 60 + int(match[2])) * 1000 + int((match[3] or "").ljust(3, "0"))
                    if int(match[2]) >= 60 or not any(abs(stamp - t) < (1 if match[3] else 1000) for t in samples):
                        self.fail("creative_timestamp", "A cited playback timestamp has no matching original-video observation.",
                                  rec.ad_variant_id, rec.source_id)
            if reference and "copy" in rec.element.casefold() and rec.source_id in source.release.ads:
                catalog = source.release.ads[rec.source_id]
                if reference not in (catalog["ad_copy"] or "") and reference != catalog["cta"]:
                    self.fail("creative_copy", "The cited line of copy is absent from the source ad.", rec.source_id)
        if unavailable and creative.get("media_required"):
            self.review("media_uninspected", "Decision-relevant media was uninspected; visual or audio claims need review.",
                        *sorted(unavailable))
        for c in trace.get("allocation_candidates", []):
            if any(r.get("code") == "placement_clearance_unverified" for r in c.get("reasons", [])):
                self.review("creative_clearance", "The planner withheld rollout pending signed creative clearance.",
                            c.get("ad_id"), c.get("scope_id"))


def evaluate(source, plan, trace, run_key):
    audit = CaseAudit(source)
    if plan is None:
        audit.fail("missing_plan", "No valid plan is present in the submitted CSV.", source.request.case_id)
        return audit
    trace = trace or {}
    if not trace:
        audit.fail("missing_trace", "The submitted case has no execution trace.", source.request.case_id)
    else:
        audit.trace(trace, run_key, plan)
    citations = {ref.source_id for ref in plan.evidence_refs_json}
    audit.citations(citations)
    if source.brief not in citations:
        audit.fail("campaign_brief", "The plan does not cite the matching campaign brief.", source.brief)
    referenced_metrics = {sid for row in plan.decision_metrics_json
                          for m in (row.primary, row.secondary, *row.additional_metrics) for sid in m.source_ids}
    if missing := referenced_metrics - citations:
        audit.fail("missing_provenance", "Decision metrics use IDs absent from the output's evidence references.", *missing)
    for row in plan.decision_metrics_json:
        audit.placement(row)
        for metric in row.additional_metrics:
            audit.scenario(metric, row.delivery_ids)
    for entry in trace.get("case_calculations", []):
        try:
            metric = (SecondaryMetric if "operator" in entry else Metric).model_validate(entry)
        except ValueError:
            audit.fail("trace_calculation", "A case-level calculation violates the metric schema.", source.request.case_id)
            continue
        audit.scenario(metric)
    check_allocations(audit, plan, trace)
    check_comparisons(audit, plan)
    audit.creative(plan, trace)
    rationale_ids = re.findall(r"\b(?:ad|scope|delivery|outcome-report|secondary-report|ad-limit|ab-test|video-segment)_[\w-]+",
                               plan.rationale)
    audit.citations(rationale_ids)
    for match in re.finditer(r"\bbook (\d+(?:\.\d+)?) USD for (ad_\w+) in [^.(]+\((scope_\w+)\)", plan.rationale, re.I):
        amount, ad, scope = match.groups()
        quotes = [a for a in plan.allocations_json if (a.ad_variant_id, a.scope.scope_id) == (ad, scope)]
        if len(quotes) != 1 or money(quotes[0].allocation_usd) != money(amount):
            audit.fail("rationale_arithmetic", "The rationale's booked amount does not match the rollout.", ad, scope)
    for a in plan.allocations_json:
        if a.ad_variant_id not in rationale_ids or a.scope.scope_id not in rationale_ids:
            audit.review("rationale_link", "The rationale does not explicitly connect the funded ad and scope to its decision.",
                         a.ad_variant_id, a.scope.scope_id)
    return audit
