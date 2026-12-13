"""Read the immutable release directly for an audit, without planner retrieval."""

import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from functools import cached_property
from pathlib import Path


TABLES = {
    "case_scopes": "scope_id", "ads": "ad_id", "delivery_report": "delivery_id",
    "outcome_reports": "report_id", "secondary_reports": "report_id",
    "ad_limits": "limit_id", "ab_tests": "comparison_id", "video_segment_metrics": "segment_report_id",
}
TERMS = "signed seven-day reconciliation"
PLAYBACK = ("country", "region", "audience", "platform", "channel", "device", "os", "language", "age_band")


def group(rows, *columns):
    result = defaultdict(list)
    for row in rows:
        key = row[columns[0]] if len(columns) == 1 else tuple(row[c] for c in columns)
        result[key].append(row)
    return result


class Release:
    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        self.records = {}
        self.index = defaultdict(list)
        for table, key in TABLES.items():
            with closing(sqlite3.connect(f"{(self.directory / (table + '.sqlite')).as_uri()}?mode=ro",
                                         uri=True)) as db:
                db.row_factory = sqlite3.Row
                rows = [dict(row) for row in db.execute(f"SELECT * FROM {table}")]
            self.records[table] = rows
            for row in rows:
                self.index[row[key]].append((table, row))
        self.ads = {r["ad_id"]: r for r in self.records["ads"]}
        self.scopes = {r["scope_id"]: r for r in self.records["case_scopes"]}
        self.deliveries = {r["delivery_id"]: r for r in self.records["delivery_report"]}
        self.by_scope = group(self.deliveries.values(), "scope_id")
        self.by_case = group(self.scopes.values(), "case_id")
        self.outcomes = group(self.records["outcome_reports"], "delivery_id", "event", "stage")
        self.secondary = group(self.records["secondary_reports"], "delivery_id", "metric")
        self.limits = group(self.records["ad_limits"], "ad_id", "scope_id")
        self.tests = group(self.records["ab_tests"], "comparison_id")
        self.test_deliveries = group(self.records["ab_tests"], "delivery_id")
        self.segments = group(self.records["video_segment_metrics"], "delivery_id")
        self.briefs = {}
        for file in (self.directory / "campaign_briefs").glob("*.md"):
            match = re.search(r"\*\*Campaign ID\*\*\s*\x60([^\x60]+)\x60", file.read_text(encoding="utf-8"))
            if match:
                self.briefs[match[1]] = file.relative_to(self.directory).as_posix()
        self.media = defaultdict(set)
        for ad in self.ads.values():
            for path in self.media_paths(ad):
                self.media[path].add(ad["ad_id"])

    @staticmethod
    def media_paths(ad):
        return re.findall(r"media/[^\s,;|]+", ad["media_path"])

    def case(self, request):
        return CaseSources(self, request)


class CaseSources:
    def __init__(self, release, request):
        self.release = release
        self.request = request
        self.cutoff = request.as_of.isoformat()
        self.question = request.question.casefold()
        self.brief = release.briefs.get(request.campaign_id)

    def ad_valid(self, ad_id, peer=True):
        ad = self.release.ads.get(ad_id)
        return bool(ad and ad["campaign_id"] == self.request.campaign_id
                    and (peer or ad["ad_source"] == "campaign"))

    def delivery_error(self, delivery_id, allow_peer=True):
        row = self.release.deliveries.get(delivery_id)
        if row is None:
            return "invalid_source"
        scope = self.release.scopes.get(row["scope_id"])
        ad = self.release.ads.get(row["ad_id"])
        if not scope or not self.ad_valid(row["ad_id"], allow_peer):
            return "unrelated_source"
        case = scope["case_id"]
        if (ad["ad_source"] == "campaign" and case != self.request.case_id
                or ad["ad_source"] == "peer" and case is not None):
            return "unrelated_source"
        return "future_evidence" if row["delivery_date"] > self.cutoff else None

    @cached_property
    def deliveries(self):
        return {
            row["delivery_id"]: row
            for scope in self.release.by_case.get(self.request.case_id, ())
            for row in self.release.by_scope.get(scope["scope_id"], ())
            if not self.delivery_error(row["delivery_id"], allow_peer=False)
        }

    @cached_property
    def comparisons(self):
        tests = {r["comparison_id"] for delivery in self.deliveries
                 for r in self.release.test_deliveries.get(delivery, ())}
        result = {}
        for key in tests:
            rows = self.release.tests[key]
            if all(r["reported_on"] <= self.cutoff and r["delivery_id"] in self.deliveries for r in rows):
                arms = group(rows, "arm_id")
                if len(arms) >= 2:
                    result[key] = arms
        return result

    def source_error(self, source_id):
        if source_id in {self.request.case_id, self.request.campaign_id, self.brief}:
            return None
        if source_id.startswith("arm_") and any(source_id in arms for arms in self.comparisons.values()):
            return None
        if source_id in self.release.media:
            if not any(self.ad_valid(ad) for ad in self.release.media[source_id]):
                return "unrelated_source"
            return None if (self.release.directory / source_id).is_file() else "invalid_source"
        entries = self.release.index.get(source_id)
        if not entries:
            return "unrelated_source" if source_id in self.release.briefs.values() else "invalid_source"
        if entries[0][0] == "ab_tests":
            if source_id in self.comparisons:
                return None
            if any(r["delivery_id"] in self.deliveries for _, r in entries):
                return "future_evidence" if any(r["reported_on"] > self.cutoff for _, r in entries) else "unrelated_source"
            return "unrelated_source"
        table, row = entries[0]
        if table == "ads":
            return None if self.ad_valid(source_id) else "unrelated_source"
        if table == "case_scopes":
            return None if row["case_id"] == self.request.case_id or (
                row["case_id"] is None and any(not self.delivery_error(d["delivery_id"])
                                              for d in self.release.by_scope[source_id])
            ) else "unrelated_source"
        if (row.get("reported_on", self.cutoff) > self.cutoff
                or row.get("effective_on", self.cutoff) > self.cutoff):
            return "future_evidence"
        if table == "ad_limits":
            scope = self.release.scopes.get(row["scope_id"], {})
            return None if scope.get("case_id") == self.request.case_id and self.ad_valid(row["ad_id"], False) else "unrelated_source"
        return self.delivery_error(row["delivery_id"])

    def outcome(self, delivery, event=None, stage="outcome"):
        key = delivery, event or self.request.success_event, stage
        rows = self.release.outcomes.get(key, ())
        if key[1:] == (self.request.success_event, "outcome") and TERMS in self.question:
            rows = [r for r in rows if TERMS in (r["measurement_definition"] or "").casefold()]
        return self.latest(rows, "report_id")

    def guardrail(self, delivery, metric=None):
        return self.latest(self.release.secondary.get((delivery, metric or self.request.secondary_metric), ()),
                           "report_id")

    def limit(self, ad_id, scope_id):
        rows = self.release.limits.get((ad_id, scope_id), ())
        return max((r for r in rows if r["reported_on"] <= self.cutoff and r["effective_on"] <= self.cutoff),
                   key=lambda r: (r["effective_on"], r["reported_on"], r["limit_id"]), default=None)

    def latest(self, rows, identifier):
        return max((r for r in rows if r["reported_on"] <= self.cutoff),
                   key=lambda r: (r["reported_on"], r[identifier]), default=None)
