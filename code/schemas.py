"""Typed request and submission records."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

CSV_COLUMNS = (
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
)

Text = Annotated[str, Field(min_length=1)]
Number = int | float
Nonnegative = Annotated[int, Field(ge=0)] | Annotated[float, Field(ge=0)]
Positive = Annotated[int, Field(gt=0)] | Annotated[float, Field(gt=0)]
MetricStatus = Literal["confirmed", "pending", "unavailable", "partial_window", "projected"]
Operator = Literal["<=", ">="]


class CampaignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, hide_input_in_errors=True)

    case_id: Text
    campaign_id: Text
    question: Text
    as_of: date
    decision_deadline: date
    budget_usd: Annotated[Decimal, Field(ge=0)]
    objective: Literal["cost_per_outcome", "max_confirmed_outcomes", "net_value"]
    success_event: Text
    outcome_value_usd: Decimal | None
    incentive_cost_usd: Decimal | None
    secondary_metric: Text
    secondary_operator: Operator
    secondary_limit_pct: Annotated[Decimal, Field(ge=0, le=100)]


class ContractModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, hide_input_in_errors=True,
    )


class ScopeRef(ContractModel):
    scope_id: Text


class Allocation(ContractModel):
    ad_variant_id: Text
    scope: ScopeRef
    allocation_usd: Positive


class Metric(ContractModel):
    name: Text
    value: Number | None
    unit: Text
    status: MetricStatus
    lower_bound: Number | None = None
    upper_bound: Number | None = None
    source_ids: list[Text] = Field(default_factory=list)
    inputs: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_value(self) -> Self:
        if self.status in {"pending", "unavailable"} and self.value is not None:
            raise ValueError("Pending or unavailable metrics must have a null value")
        if self.status in {"confirmed", "projected"} and self.value is None:
            raise ValueError("Confirmed or projected metrics must have a numeric value")
        if self.lower_bound is not None and self.upper_bound is not None and self.lower_bound > self.upper_bound:
            raise ValueError("A lower bound must not exceed its upper bound")
        return self


class SecondaryMetric(Metric):
    operator: Operator
    limit: Number
    meets_limit: bool | None
    numerator: Annotated[int, Field(ge=0)] | None = None
    denominator: Annotated[int, Field(ge=0)] | None = None


class DecisionMetrics(ContractModel):
    ad_variant_id: Text
    scope: ScopeRef
    primary: Metric
    secondary: SecondaryMetric
    spend_usd: Nonnegative | None = None
    qualifying_outcomes: Annotated[int, Field(ge=0)] | None = None
    delivery_ids: list[Text] = Field(default_factory=list)
    additional_metrics: list[SecondaryMetric | Metric] = Field(default_factory=list)


class CreativeRecommendation(ContractModel):
    ad_variant_id: Text | None
    element: Text
    proposed_change: Text
    reference: Text | None = None
    # These two optional annotations appear in the worked plans.
    reason: Text | None = None
    source_id: Text | None = None


class Comparison(ContractModel):
    arms: Annotated[list[Text], Field(min_length=2)]
    varied: list[Text]
    held_fixed: list[Text]


class ArmReadout(ContractModel):
    arm_id: Text
    delivery_ids: list[Text]
    spend_usd: Nonnegative
    qualifying_outcomes: int | None
    primary: Metric | None
    secondary: SecondaryMetric | None
    deliveries: list[DecisionMetrics]


class AnalyzedComparison(Comparison):
    status: Literal["analyzed"]
    comparison_id: Text
    finding: Text
    arm_results: list[ArmReadout] = Field(default_factory=list)
    interpretation: Literal["isolated_element", "combined_treatment", "confounded", "unresolved"] | None = None
    allocation_effect: Text | None = None


class ProposedComparison(Comparison):
    status: Literal["proposed"]
    comparison_id: None
    decision_rule: Text
    estimated_cost_usd: Nonnegative | None = None
    available_for_test_usd: Nonnegative | None = None
    fits_budget: bool | None = None
    fits_deadline: bool | None = None
    sample_size_per_arm: Annotated[int, Field(gt=0)] | None = None
    delivery_days: Annotated[int, Field(ge=0)] | None = None
    reporting_days: Annotated[int, Field(ge=0)] | None = None
    estimated_result_date: date | None = None
    fits_roster: bool | None = None
    funding_shortfall_usd: Nonnegative | None = None
    control_media_usd: Nonnegative | None = None
    treatment_media_usd: Nonnegative | None = None
    setup_fee_usd: Nonnegative | None = None
    affordable_media_per_arm_usd: Nonnegative | None = None
    feasibility_note: Text | None = None

    @model_validator(mode="after")
    def validate_cost_fields(self) -> Self:
        fields = (self.estimated_cost_usd, self.available_for_test_usd, self.fits_budget)
        if any(value is not None for value in fields) and any(value is None for value in fields):
            raise ValueError("A priced test requires its cost, available budget, and budget result")
        return self


ComparisonRecord = Annotated[AnalyzedComparison | ProposedComparison, Field(discriminator="status")]


class EvidenceRef(ContractModel):
    source_id: Text
    detail: Text


class CampaignPlan(ContractModel):
    case_id: Text
    allocations_json: list[Allocation]
    unallocated_budget_usd: Nonnegative
    decision_metrics_json: list[DecisionMetrics]
    creative_recommendations_json: list[CreativeRecommendation]
    comparisons_json: list[ComparisonRecord]
    evidence_refs_json: list[EvidenceRef]
    rationale: Text


class SmokeReply(ContractModel):
    status: Literal["ok"]
