"""Release records and typed views of the evidence visible for one request."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from schemas import CampaignRequest

ReportStatus = Literal["confirmed", "pending", "unavailable", "partial_window"]


@dataclass(frozen=True)
class CampaignBrief:
    campaign_id: str
    path: str
    markdown: str


@dataclass(frozen=True)
class CaseScope:
    scope_id: str
    case_id: str | None
    country: str
    region: str | None
    audience: str
    platform: str
    channel: str
    device: str | None
    os: str | None
    language: str | None
    age_band: str | None
    eligible: bool | None
    max_spend_usd: Decimal | None
    delivery_ids: tuple[str, ...]


@dataclass(frozen=True)
class Ad:
    ad_id: str
    campaign_id: str
    ad_copy: str | None
    cta: str | None
    media_path: str
    ad_source: Literal["campaign", "peer"]
    brand: str

    @property
    def media_paths(self) -> tuple[str, ...]:
        return tuple(path.strip() for path in self.media_path.splitlines() if path.strip())


@dataclass(frozen=True)
class Delivery:
    delivery_id: str
    scope_id: str
    delivery_date: date
    impressions: int
    clicks: int
    interactions: int | None
    video_starts: int | None
    spend_usd: Decimal
    ad_id: str


@dataclass(frozen=True)
class OutcomeReport:
    report_id: str
    delivery_id: str
    event: str
    stage: Literal["funnel", "outcome"]
    count: int | None
    reported_on: date
    settles_on: date | None
    measurement_definition: str | None


@dataclass(frozen=True)
class SecondaryReport:
    report_id: str
    delivery_id: str
    metric: str
    numerator: int | None
    denominator: int | None
    window_days: int
    reported_on: date
    settles_on: date | None


@dataclass(frozen=True)
class AdLimit:
    limit_id: str
    scope_id: str
    ad_id: str
    max_spend_usd: Decimal | None
    remaining_capacity: int | None
    effective_on: date
    reported_on: date
    reason: str


@dataclass(frozen=True)
class ComparisonMember:
    comparison_id: str
    arm_id: str
    delivery_id: str
    assignment_method: str
    changed_element: str
    held_fixed: str
    reported_on: date


@dataclass(frozen=True)
class ComparisonArm:
    arm_id: str
    members: tuple[ComparisonMember, ...]


@dataclass(frozen=True)
class CompletedComparison:
    comparison_id: str
    arms: tuple[ComparisonArm, ...]


@dataclass(frozen=True)
class VideoSegment:
    segment_report_id: str
    delivery_id: str
    segment_start_ms: int
    segment_end_ms: int
    playbacks_at_start: int
    playbacks_at_end: int
    cta_clicks: int | None
    reported_on: date


@dataclass(frozen=True)
class OutcomeResult:
    delivery_id: str
    event: str
    status: ReportStatus
    report: OutcomeReport | None


@dataclass(frozen=True)
class PartialReview:
    source_id: str
    reviewed: int
    unresolved: int
    observed_violations: int


@dataclass(frozen=True)
class SecondaryResult:
    delivery_id: str
    metric: str
    status: ReportStatus
    report: SecondaryReport | None
    partial_review: PartialReview | None = None


@dataclass(frozen=True)
class RetrievalStep:
    tool: str
    parameters: dict[str, object]
    retrieved_source_ids: tuple[str, ...]
    cutoff_checks: tuple[str, ...]
    selected_source_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvidenceBundle:
    request: CampaignRequest
    brief: CampaignBrief
    scopes: tuple[CaseScope, ...]
    client_ads: tuple[Ad, ...]
    client_deliveries: tuple[Delivery, ...]
    peer_scopes: tuple[CaseScope, ...]
    peer_ads: tuple[Ad, ...]
    peer_deliveries: tuple[Delivery, ...]
    outcome_reports: tuple[OutcomeReport, ...]
    secondary_reports: tuple[SecondaryReport, ...]
    success_outcomes: tuple[OutcomeResult, ...]
    requested_secondary: tuple[SecondaryResult, ...]
    ad_limits: tuple[AdLimit, ...]
    comparisons: tuple[CompletedComparison, ...]
    video_segments: tuple[VideoSegment, ...]
    retrievals: tuple[RetrievalStep, ...]
