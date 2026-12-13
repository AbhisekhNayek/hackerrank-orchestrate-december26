"""Read-only SQLite tools scoped to a single CampaignIQ request."""

import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

from schemas import CampaignRequest
from tools.csv_io import read_requests
from tools.evidence_models import (
    Ad, AdLimit, CampaignBrief, CaseScope, ComparisonArm, ComparisonMember, CompletedComparison, Delivery,
    EvidenceBundle, OutcomeReport, RetrievalStep, SecondaryReport, VideoSegment,
)
from tools.report_selection import latest, primary_results, secondary_results, select_outcomes

AdSource = Literal["campaign", "peer"]
DATABASES = ("ads", "delivery_report", "outcome_reports", "secondary_reports", "ad_limits", "ab_tests",
             "video_segment_metrics")


def _parameters(values: tuple) -> str:
    return ", ".join("?" for _ in values)


def _money(value: float | None) -> Decimal | None:
    return Decimal(str(value)) if value is not None else None


def _dates(row: sqlite3.Row, *fields: str) -> dict:
    values = dict(row)
    for field in fields:
        if values[field] is not None:
            values[field] = date.fromisoformat(values[field])
    return values


class EvidenceStore:
    def __init__(self, dataset: Path, requests_path: Path | None = None):
        self.dataset = dataset.resolve()
        self.requests_path = requests_path
        self._briefs: dict[str, CampaignBrief] | None = None

    def marketing_requests(
        self, *, case_id: str | None = None, campaign_id: str | None = None,
    ) -> list[CampaignRequest]:
        requests = read_requests(self.requests_path or self.dataset / "marketing_requests.csv")
        return [row for row in requests if (case_id is None or row.case_id == case_id)
                and (campaign_id is None or row.campaign_id == campaign_id)]

    def campaign_brief(self, campaign_id: str) -> CampaignBrief:
        if self._briefs is None:
            briefs: dict[str, CampaignBrief] = {}
            for path in sorted((self.dataset / "campaign_briefs").glob("*.md")):
                markdown = path.read_text(encoding="utf-8-sig")
                match = re.search(r"^\s*-\s+\*\*Campaign ID\*\*\s+`([^`]+)`", markdown, re.MULTILINE)
                if match:
                    key = match.group(1)
                    if key in briefs:
                        raise OSError("Duplicate campaign brief ID")
                    briefs[key] = CampaignBrief(key, path.relative_to(self.dataset).as_posix(), markdown)
            self._briefs = briefs
        brief = self._briefs.get(campaign_id)
        if brief is None:
            raise OSError(f"No campaign brief found for {campaign_id}")
        return brief

    @contextmanager
    def tools_for(self, request: CampaignRequest) -> Iterator["EvidenceTools"]:
        def uri(name: str) -> str:
            return (self.dataset / f"{name}.sqlite").as_uri() + "?mode=ro"

        with closing(sqlite3.connect(uri("case_scopes"), uri=True)) as db:
            db.row_factory = sqlite3.Row
            for name in DATABASES:
                db.execute("ATTACH DATABASE ? AS ?", (uri(name), name))
            db.execute("PRAGMA query_only = ON")
            yield EvidenceTools(db, request)

    def case_scopes(self, request: CampaignRequest) -> list[CaseScope]:
        with self.tools_for(request) as tools:
            return list(tools.case_scopes())

    def for_request(self, request: CampaignRequest) -> EvidenceBundle:
        brief = self.campaign_brief(request.campaign_id)
        with self.tools_for(request) as tools:
            tools.record("marketing_requests", (request.case_id,), parameters={
                "source": self.requests_path.name if self.requests_path else "typed_request",
            })
            tools.record("campaign_brief", (brief.campaign_id,), parameters={"path": brief.path})
            client = tools.delivery_reports()
            peers = tools.delivery_reports("peer")
            scopes = tools.case_scopes()
            peer_scopes = tools.case_scopes("peer")
            client_ads = tools.ad_catalog()
            peer_ads = tools.ad_catalog("peer")
            outcomes = tools.outcome_reports()
            secondary = tools.secondary_reports()
            limits = tools.ad_limits()
            comparisons = tools.completed_comparisons()
            segments = tools.video_segment_metrics()
            primary = primary_results(client, outcomes, request.success_event, request.as_of)
            guardrail = secondary_results(client, secondary, request)
            reports = tuple(result.report for result in (*primary, *guardrail) if result.report is not None)
            handoff_ids = tuple(result.partial_review.source_id for result in guardrail if result.partial_review)
            tools.record("report_maturity", (*(row.report_id for row in reports), *handoff_ids), parameters={
                "success_event": request.success_event, "secondary_metric": request.secondary_metric,
            }, checks=("exact success event and outcome stage", "exact secondary metric", "reported_on <= as_of",
                       "settles_on is an expected date and never establishes a settled value"))
        return EvidenceBundle(
            request=request, brief=brief, scopes=scopes, client_ads=client_ads, client_deliveries=client,
            peer_scopes=peer_scopes, peer_ads=peer_ads, peer_deliveries=peers, outcome_reports=outcomes,
            secondary_reports=secondary, success_outcomes=primary, requested_secondary=guardrail, ad_limits=limits,
            comparisons=comparisons, video_segments=segments, retrievals=tuple(tools.steps),
        )


class EvidenceTools:
    """Tools share one read-only connection and cannot widen the request's delivery set."""

    def __init__(self, db: sqlite3.Connection, request: CampaignRequest):
        self.db = db
        self.request = request
        self.cutoff = request.as_of.isoformat()
        self.steps: list[RetrievalStep] = []
        self._deliveries: dict[AdSource, tuple[Delivery, ...]] = {}

    def record(
        self, tool: str, source_ids: Iterable[str], *, parameters: dict[str, object] | None = None,
        checks: tuple[str, ...] = (), selected: Iterable[str] = (),
    ) -> None:
        context = {"case_id": self.request.case_id, "campaign_id": self.request.campaign_id, "as_of": self.cutoff}
        self.steps.append(RetrievalStep(tool, {**context, **(parameters or {})}, tuple(dict.fromkeys(source_ids)),
                                        checks, tuple(dict.fromkeys(selected))))

    def _dated_deliveries(self, source: AdSource) -> tuple[Delivery, ...]:
        if source not in self._deliveries:
            rows = self.db.execute(
                """SELECT d.* FROM delivery_report.delivery_report AS d
                     JOIN main.case_scopes AS s USING (scope_id)
                     JOIN ads.ads AS a USING (ad_id)
                    WHERE a.campaign_id = ? AND a.ad_source = ? AND d.delivery_date <= ?
                      AND ((? = 'campaign' AND s.case_id = ?) OR (? = 'peer' AND s.case_id IS NULL))
                    ORDER BY d.delivery_id""",
                (self.request.campaign_id, source, self.cutoff, source, self.request.case_id, source),
            )
            self._deliveries[source] = tuple(
                Delivery(**{**_dates(row, "delivery_date"), "spend_usd": _money(row["spend_usd"])}) for row in rows
            )
        return self._deliveries[source]

    def delivery_reports(
        self, source: AdSource = "campaign", *, scope_id: str | None = None,
        ad_id: str | None = None, delivery_id: str | None = None,
    ) -> tuple[Delivery, ...]:
        deliveries = tuple(row for row in self._dated_deliveries(source)
                           if (scope_id is None or row.scope_id == scope_id)
                           and (ad_id is None or row.ad_id == ad_id)
                           and (delivery_id is None or row.delivery_id == delivery_id))
        self.record("delivery_reports", (row.delivery_id for row in deliveries),
                    parameters={"ad_source": source, "scope_id": scope_id, "ad_id": ad_id, "delivery_id": delivery_id},
                    checks=("delivery_date <= as_of", "matched case scope or campaign-linked peer scope"))
        return deliveries

    def case_scopes(self, source: AdSource = "campaign") -> tuple[CaseScope, ...]:
        by_scope: dict[str, list[str]] = defaultdict(list)
        for delivery in self._dated_deliveries(source):
            by_scope[delivery.scope_id].append(delivery.delivery_id)
        if source == "campaign":
            rows = self.db.execute("SELECT * FROM main.case_scopes WHERE case_id = ? ORDER BY scope_id",
                                   (self.request.case_id,))
        elif by_scope:
            rows = self.db.execute(f"SELECT * FROM main.case_scopes WHERE scope_id IN ({_parameters(tuple(by_scope))}) "
                                   "AND case_id IS NULL ORDER BY scope_id", tuple(by_scope))
        else:
            rows = ()
        scopes = tuple(CaseScope(**{**dict(row),
                                    "eligible": None if row["eligible"] is None else bool(row["eligible"]),
                                    "max_spend_usd": _money(row["max_spend_usd"]),
                                    "delivery_ids": tuple(by_scope[row["scope_id"]])}) for row in rows)
        self.record("case_scopes", (row.scope_id for row in scopes), parameters={"ad_source": source},
                    checks=("associated delivery_date <= as_of",))
        return scopes

    def ad_catalog(self, source: AdSource = "campaign", *, ad_id: str | None = None) -> tuple[Ad, ...]:
        dated = {row.ad_id for row in self._dated_deliveries(source)}
        rows = self.db.execute("SELECT * FROM ads.ads WHERE campaign_id = ? AND ad_source = ? ORDER BY ad_id",
                               (self.request.campaign_id, source))
        ads = tuple(Ad(**dict(row)) for row in rows if row["ad_id"] in dated
                    and (ad_id is None or row["ad_id"] == ad_id))
        self.record("ad_catalog", (row.ad_id for row in ads), parameters={"ad_source": source, "ad_id": ad_id},
                    checks=("associated delivery_date <= as_of",))
        return ads

    def _delivery_ids(self, delivery_id: str | None, source: AdSource | None = None) -> tuple[str, ...]:
        sources = (source,) if source is not None else ("campaign", "peer")
        return tuple(row.delivery_id for group in sources for row in self._dated_deliveries(group)
                     if delivery_id is None or row.delivery_id == delivery_id)

    def outcome_reports(
        self, *, delivery_id: str | None = None, source: AdSource | None = None,
    ) -> tuple[OutcomeReport, ...]:
        ids = self._delivery_ids(delivery_id, source)
        rows = () if not ids else self.db.execute(
            f"""SELECT * FROM outcome_reports.outcome_reports WHERE delivery_id IN ({_parameters(ids)})
                  AND reported_on <= ? ORDER BY delivery_id, event, stage, reported_on DESC, report_id""",
            (*ids, self.cutoff),
        )
        visible = tuple(OutcomeReport(**_dates(row, "reported_on", "settles_on")) for row in rows)
        selected = select_outcomes(visible, self.request)
        self.record("outcome_reports", (row.report_id for row in visible),
                    parameters={"delivery_ids": ids, "requested_delivery_id": delivery_id, "ad_source": source,
                                "success_event": self.request.success_event},
                    checks=("delivery_date <= as_of", "reported_on <= as_of", "latest compatible snapshot"),
                    selected=(row.report_id for row in selected))
        return selected

    def secondary_reports(
        self, *, delivery_id: str | None = None, source: AdSource | None = None,
    ) -> tuple[SecondaryReport, ...]:
        ids = self._delivery_ids(delivery_id, source)
        rows = () if not ids else self.db.execute(
            f"""SELECT * FROM secondary_reports.secondary_reports WHERE delivery_id IN ({_parameters(ids)})
                  AND reported_on <= ? ORDER BY delivery_id, metric, reported_on DESC, report_id""",
            (*ids, self.cutoff),
        )
        visible = tuple(SecondaryReport(**_dates(row, "reported_on", "settles_on")) for row in rows)
        selected = latest(visible, lambda row: (row.delivery_id, row.metric))
        self.record("secondary_reports", (row.report_id for row in visible),
                    parameters={"delivery_ids": ids, "requested_delivery_id": delivery_id, "ad_source": source,
                                "secondary_metric": self.request.secondary_metric},
                    checks=("delivery_date <= as_of", "reported_on <= as_of", "latest snapshot regardless of maturity"),
                    selected=(row.report_id for row in selected))
        return selected

    def ad_limits(self, *, scope_id: str | None = None, ad_id: str | None = None) -> tuple[AdLimit, ...]:
        pairs = tuple(sorted({(row.scope_id, row.ad_id) for row in self._dated_deliveries("campaign")
                              if (scope_id is None or row.scope_id == scope_id) and (ad_id is None or row.ad_id == ad_id)}))
        placeholders = ", ".join("(?, ?)" for _ in pairs)
        rows = () if not pairs else self.db.execute(
            f"""SELECT * FROM ad_limits.ad_limits WHERE (scope_id, ad_id) IN (VALUES {placeholders})
                  AND reported_on <= ? AND effective_on <= ?
                ORDER BY scope_id, ad_id, effective_on DESC, reported_on DESC, limit_id""",
            (*(item for pair in pairs for item in pair), self.cutoff, self.cutoff),
        )
        visible = tuple(AdLimit(**{**_dates(row, "effective_on", "reported_on"),
                                   "max_spend_usd": _money(row["max_spend_usd"])}) for row in rows)
        selected = latest(visible, lambda row: (row.scope_id, row.ad_id))
        self.record("ad_limits", (row.limit_id for row in visible),
                    parameters={"scope_id": scope_id, "ad_id": ad_id, "scope_ad_pairs": pairs},
                    checks=("delivery_date <= as_of", "reported_on <= as_of", "effective_on <= as_of",
                            "latest effective date then latest publication"),
                    selected=(row.limit_id for row in selected))
        return selected

    def completed_comparisons(self, *, comparison_id: str | None = None) -> tuple[CompletedComparison, ...]:
        ids = self._delivery_ids(None, "campaign")
        rows = () if not ids else self.db.execute(
            f"""SELECT * FROM ab_tests.ab_tests
                 WHERE (? IS NULL OR comparison_id = ?) AND comparison_id IN (
                      SELECT comparison_id FROM ab_tests.ab_tests GROUP BY comparison_id
                      HAVING COUNT(DISTINCT arm_id) >= 2
                         AND COUNT(*) = SUM(CASE WHEN reported_on <= ? AND delivery_id IN ({_parameters(ids)})
                                                  THEN 1 ELSE 0 END)
                 ) ORDER BY comparison_id, arm_id, delivery_id""",
            (comparison_id, comparison_id, self.cutoff, *ids),
        )
        grouped: dict[str, dict[str, list[ComparisonMember]]] = defaultdict(lambda: defaultdict(list))
        members = tuple(ComparisonMember(**_dates(row, "reported_on")) for row in rows)
        for member in members:
            grouped[member.comparison_id][member.arm_id].append(member)
        comparisons = tuple(CompletedComparison(key, tuple(ComparisonArm(arm, tuple(items)) for arm, items in arms.items()))
                            for key, arms in grouped.items())
        self.record("completed_comparisons", (identifier for member in members
                    for identifier in (member.comparison_id, member.arm_id, member.delivery_id)),
                    parameters={"comparison_id": comparison_id, "case_delivery_ids": ids},
                    checks=("all member reported_on <= as_of", "all member delivery_date <= as_of",
                            "all members belong to the requesting case and campaign", "at least two complete arms"))
        return comparisons

    def video_segment_metrics(self, *, delivery_id: str | None = None) -> tuple[VideoSegment, ...]:
        ids = self._delivery_ids(delivery_id)
        rows = () if not ids else self.db.execute(
            f"""SELECT * FROM video_segment_metrics.video_segment_metrics WHERE delivery_id IN ({_parameters(ids)})
                  AND reported_on <= ? ORDER BY delivery_id, segment_start_ms, segment_end_ms,
                                                 reported_on DESC, segment_report_id""",
            (*ids, self.cutoff),
        )
        visible = tuple(VideoSegment(**_dates(row, "reported_on")) for row in rows)
        selected = latest(visible, lambda row: (row.delivery_id, row.segment_start_ms, row.segment_end_ms))
        self.record("video_segment_metrics", (row.segment_report_id for row in visible),
                    parameters={"delivery_ids": ids, "requested_delivery_id": delivery_id},
                    checks=("delivery_date <= as_of", "reported_on <= as_of", "latest snapshot per playback interval"),
                    selected=(row.segment_report_id for row in selected))
        return selected
