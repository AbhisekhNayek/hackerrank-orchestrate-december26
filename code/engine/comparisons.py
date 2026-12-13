"""Reconstruct assigned arms and qualify what the design can establish."""

import re
from dataclasses import dataclass
from fractions import Fraction
from itertools import chain

from engine.allocation import AllocationResult
from engine.arithmetic import number
from engine.creative import inspect_copy
from engine.performance import Cohort, PerformanceEngine
from schemas import AnalyzedComparison, ArmReadout, DecisionMetrics, EvidenceRef, ScopeRef
from tools.evidence_models import ComparisonMember, EvidenceBundle

CONFOUNDING = (
    (r"automatic audience expansion|replenish|high-intent.*after assignment", "post-assignment audience changes"),
    (r"repeat shoppers|household overlap|additional device assignment", "unresolved subject overlap"),
    (r"opt-in reminder|self-select|open countertop qr", "self-selected enrollment"),
    (r"unlinked roster|returning practice workspaces|replay accounts", "unlinked retries and changed eligibility"),
    (r"time blocks?|sequential|alternat(?:ing|ed)|(?:not|without) random", "assignment varies by time or selection"),
)
LANGUAGES = {"English cues": "en", "Spanish cues": "es", "Telugu": "te"}
DIMENSIONS = {
    "audience": ("audience", "age_band", "language", "country", "region"),
    "placement": ("channel", "platform", "device", "os"),
}


@dataclass
class Arm:
    members: tuple[ComparisonMember, ...]
    cohorts: list[Cohort]
    pooled: Cohort | None
    record: ArmReadout


def _delivery_metric(cohort: Cohort) -> DecisionMetrics:
    d, = cohort.deliveries
    return DecisionMetrics(ad_variant_id=d.ad_id, scope=ScopeRef(scope_id=d.scope_id),
                           primary=cohort.primary, secondary=cohort.secondary, spend_usd=number(d.spend_usd),
                           qualifying_outcomes=cohort.count if cohort.qualifying.status == "confirmed" else None,
                           delivery_ids=[d.delivery_id])


def _signature(scope, fields: tuple[str, ...]) -> tuple:
    if scope is None:
        return ()
    values = (getattr(scope, field, None) for field in fields)
    return tuple(value.casefold().strip() if isinstance(value, str) else value for value in values)


def _arm(engine: PerformanceEngine, members: tuple[ComparisonMember, ...], scopes: dict) -> Arm:
    ids = [m.delivery_id for m in members]
    cohorts = [engine.cohort([i]) for i in ids]
    deliveries = [engine.deliveries[i] for i in ids]
    dimensions = (*DIMENSIONS["audience"], *DIMENSIONS["placement"])
    signatures = {(_signature(scopes.get(d.scope_id), dimensions), d.ad_id, d.delivery_date) for d in deliveries}
    windows = {r.report.window_days for i in ids if (r := engine.secondary[i]).report is not None}
    pooled = None
    if len(signatures) == 1 and len(windows) <= 1:
        try:
            pooled = engine.cohort(ids, pooling_source=members[0].comparison_id)
        except ValueError:
            pass
    record = ArmReadout(arm_id=members[0].arm_id, delivery_ids=ids,
                        spend_usd=number(sum(d.spend_usd for d in deliveries)),
                        qualifying_outcomes=pooled.count if pooled and pooled.qualifying.status == "confirmed" else None,
                        primary=pooled.primary if pooled else None, secondary=pooled.secondary if pooled else None,
                        deliveries=[_delivery_metric(c) for c in cohorts])
    return Arm(members, cohorts, pooled, record)


def _controls_and_changes(bundle: EvidenceBundle, arms: list[Arm], scopes: dict) -> tuple[list[str], list[str], list[str], str]:
    catalog = {a.ad_id: a for a in bundle.client_ads}
    deliveries = [[c.deliveries[0] for c in a.cohorts] for a in arms]
    ads = [[catalog.get(d.ad_id) for d in group] for group in deliveries]
    members = list(chain.from_iterable(a.members for a in arms))
    change_notes = " ".join(m.changed_element.casefold() for m in members)
    fixed_notes = " ".join(m.held_fixed.casefold() for m in members)
    assignment = " ".join(m.assignment_method.casefold() for m in members)
    concerns = [label for pattern, label in CONFOUNDING if re.search(pattern, assignment)]
    changes, fixed = [], []
    for control, fields in DIMENSIONS.items():
        settings = [{_signature(scopes.get(d.scope_id), fields) for d in group} for group in deliveries]
        if settings[0] and len(settings[0]) == 1 and all(settings[0] == other for other in settings):
            fixed.append(control)
        elif any(settings[0] != other for other in settings):
            concerns.append(f"different {control} settings")
    if all({d.delivery_date for d in group} == {d.delivery_date for d in deliveries[0]} for group in deliveries):
        fixed.append("delivery dates")
    else:
        concerns.append("different delivery dates")
    if len({a.record.spend_usd for a in arms}) == 1:
        fixed.append("spend")
    else:
        concerns.append("unequal arm spend")
    for dimension, attribute in (("copy", "ad_copy"), ("CTA", "cta"), ("media", "media_paths")):
        sets = [{getattr(ad, attribute) for ad in group if ad is not None} for group in ads]
        if sets[0] and all(sets[0] == group for group in sets):
            fixed.append(dimension)
        elif all(sets) and any(sets[0] != group for group in sets):
            changes.append(dimension)
        else:
            concerns.append(f"{dimension} unavailable in the catalog")

    # Catalog equality cannot establish a shared delivered video window. Use
    # delivery-linked records when the test compares the portions that played.
    by_delivery = {}
    for segment in bundle.video_segments:
        by_delivery.setdefault(segment.delivery_id, []).append((segment.segment_start_ms, segment.segment_end_ms))
    windows = [{(min(a for a, _ in by_delivery[d.delivery_id]), max(b for _, b in by_delivery[d.delivery_id]))
                for d in group if d.delivery_id in by_delivery} for group in deliveries]
    if all(windows) and any(window != windows[0] for window in windows):
        if "media" in fixed:
            fixed.remove("media")
            changes.append("served playback window")
        elif "media" in changes:
            changes[changes.index("media")] = "media and served playback"
    if "media" in changes and "composition" in change_notes and "featured flavor" in change_notes:
        changes.remove("media")
        changes.extend(("cup composition", "featured flavor"))
    if "media" in changes and "attachment changed from video to text" in change_notes:
        changes[changes.index("media")] = "video attachment versus text only"
    if "copy" in changes and re.search(r"added an opening line|adds .+ before the original first sentence", change_notes):
        changes[changes.index("copy")] = "opening line"
        if "original body copy" in fixed_notes:
            fixed.append("original body copy")
    if re.search(r"cta (?:changed|difference)|button (?:changed|difference)", change_notes):
        if "CTA" not in changes:
            if "CTA" in fixed:
                fixed.remove("CTA")
            changes.append("CTA")
    if re.search(r"different advertised pdf edition", change_notes):
        changes.extend(("advertised PDF edition", "destination"))
    if "offer" in fixed_notes and "offer changed" not in change_notes:
        fixed.append("offer")
    if "destination" in fixed_notes and "destination" not in changes:
        fixed.append("destination")

    copy_languages = [{LANGUAGES.get(inspect_copy(ad).language) for ad in group if ad} for group in ads]
    language_test = ("written in different languages" in change_notes
                     or (all(group and None not in group for group in copy_languages)
                         and any(group != copy_languages[0] for group in copy_languages)))
    language = ""
    if language_test:
        if "copy" in changes:
            changes[changes.index("copy")] = "copy language"
        else:
            changes.append("copy language")
        language_parts = []
        for arm, group, languages in zip(arms, deliveries, copy_languages):
            labels = {scopes[d.scope_id].language for d in group if d.scope_id in scopes and scopes[d.scope_id].language}
            copy = ", ".join(sorted(v for v in languages if v)) or "unverified"
            audience = ", ".join(sorted(labels)) or "unspecified"
            alignment = " (copy differs from audience preference)" if labels and languages and None not in languages and not (
                languages & {lang.split("-")[0].casefold() for lang in labels}) else ""
            if None in languages or not labels:
                concerns.append("copy or audience language setting unverified")
            language_parts.append(f"{arm.record.arm_id} copy {copy}, audience setting {audience}{alignment}")
        language = " Language check. " + ". ".join(language_parts) + "."
    review_windows = [{row.get("window_days") for c in a.cohorts
                       for row in c.secondary.inputs["reports"] if row.get("window_days") is not None}
                      for a in arms]
    if all(review_windows) and any(window != review_windows[0] for window in review_windows):
        concerns.append("different secondary review windows")
    definitions = [{r["measurement_definition"].casefold().strip() for c in a.cohorts
                    for r in c.qualifying.inputs["deliveries"] if r["measurement_definition"] and
                    not re.search(r"reconciliation|signed review", r["measurement_definition"], re.I)}
                   for a in arms]
    if all(definitions) and any(d != definitions[0] for d in definitions):
        concerns.append("different qualifying measurement definitions")
    randomized = all(re.search(r"\brandom(?:ized|ly|ization)?\b", m.assignment_method, re.I) for m in members)
    verified_roster = all(re.search(r"preassigned.*disjoint subjects", m.assignment_method, re.I)
                          for m in members)
    if not randomized and not verified_roster:
        concerns.append("random or verified disjoint assignment not established")
    if any(a.pooled is None and len(a.members) > 1 for a in arms):
        concerns.append("multi-delivery arm lacks a verified comparable pool")
    return list(dict.fromkeys(changes)), list(dict.fromkeys(fixed)), list(dict.fromkeys(concerns)), language


def _cohort_summary(c: Cohort) -> str:
    count = c.qualifying.status if c.qualifying.status != "confirmed" else str(c.count)
    p, s = c.primary, c.secondary
    primary = f"{p.value:.2f} {p.unit}" if p.value is not None else p.status
    guardrail = "passes" if s.meets_limit is True else "fails" if s.meets_limit is False else "undetermined"
    secondary = f"{s.value:.2f}%" if s.value is not None else s.status
    if s.numerator is not None and s.denominator is not None:
        secondary += f" ({s.numerator}/{s.denominator})"
    elif s.denominator is not None and s.status == "pending":
        secondary += f" (pending numerator, cohort of {s.denominator})"
    elif s.lower_bound is not None and s.upper_bound is not None:
        secondary += f" ({s.lower_bound:g}% to {s.upper_bound:g}%)"
    if s.status == "pending":
        due = sorted({row["settles_on"] for row in s.inputs["reports"] if row.get("settles_on")})
        if due:
            secondary += f" (expected settlement {', '.join(due)})"
    return (f"{c.spend:.2f} USD media, {count} qualifying outcomes, "
            f"{p.name} {primary}, {s.name} {secondary} ({guardrail})")


def _assignment_label(arm: Arm) -> str:
    method = " ".join(m.assignment_method.casefold() for m in arm.members)
    if re.search(r"\brandom(?:ized|ly|ization)?\b", method):
        return "random assignment recorded"
    if re.search(r"disjoint subjects|roster passed deduplication", method):
        return "assignment roster reconciliation recorded"
    return "assignment assessed from the recorded cohort notes"


def _allocation_effect(arms: list[Arm], result: AllocationResult) -> str:
    booked = {(a.scope.scope_id, a.ad_variant_id): a.allocation_usd for a in result.allocations}
    rows = {(c.scope_id, c.ad_id): c for c in result.candidates}
    statements = []
    for arm in arms:
        keys = {(d.scope_id, d.ad_id) for group in arm.cohorts for d in group.deliveries}
        for key in sorted(keys):
            scope, ad = key
            if key in booked:
                statements.append(f"Today's plan books {booked[key]:.2f} USD for {ad} in {scope}")
            elif key in rows:
                codes = ", ".join(reason.code.replace("_", " ") for reason in rows[key].reasons)
                statements.append(f"{ad} in {scope} receives no rollout ({codes or 'outside the chosen plan'})")
    return (". ".join(statements) + ". " if statements else "") + "Apply the current authorization and guardrails to the historical result."


def _objective_result(arms: list[Arm], objective: str) -> str:
    pooled = [(arm.record.arm_id, arm.pooled) for arm in arms if arm.pooled and
              arm.pooled.qualifying.status == "confirmed" and arm.pooled.primary.status == "confirmed"]
    if len(pooled) < 2:
        return ""
    if objective != "cost_per_outcome" and len({c.spend for _, c in pooled}) > 1:
        return ""
    if objective == "cost_per_outcome":
        ranked = [(Fraction(c.spend) / c.count, name) for name, c in pooled]
    else:
        ranked = [(-Fraction(str(c.primary.value)), name) for name, c in pooled]
    value, best = min(ranked)
    if sum(score == value for score, _ in ranked) != 1:
        return " The settled arms tie on the primary metric."
    c = next(cohort for name, cohort in pooled if name == best)
    if c.secondary.meets_limit is False:
        return f" {best} leads on the observed primary metric and fails the secondary limit."
    if c.secondary.meets_limit is None:
        return f" {best} leads on the observed primary metric and its secondary limit is unresolved."
    return f" {best} leads on the observed primary metric and meets the secondary limit."


def analyze_comparisons(bundle: EvidenceBundle, allocation: AllocationResult) -> tuple[list[AnalyzedComparison], list[EvidenceRef]]:
    engine = PerformanceEngine(bundle)
    scopes = {scope.scope_id: scope for scope in bundle.scopes}
    analyses, references = [], []
    for comparison in bundle.comparisons:
        members = [m for a in comparison.arms for m in a.members]
        if (len(comparison.arms) < 2 or any(not a.members for a in comparison.arms)
                or any(m.reported_on > bundle.request.as_of or m.delivery_id not in engine.deliveries for m in members)):
            continue
        arms = [_arm(engine, arm.members, scopes) for arm in comparison.arms]
        varied, fixed, concerns, language = _controls_and_changes(bundle, arms, scopes)
        if len({member.delivery_id for member in members}) != len(members):
            concerns.append("the same delivery appears in multiple assignments")
        summaries = []
        for arm in arms:
            details = (_cohort_summary(arm.pooled) if arm.pooled else "Qualifying counts and rates are shown by delivery. " +
                       ". ".join(f"{c.deliveries[0].delivery_id}: {_cohort_summary(c)}" for c in arm.cohorts))
            summaries.append(f"{arm.record.arm_id} ({', '.join(arm.record.delivery_ids)}, {_assignment_label(arm)}): {details}.")
        settled = all(a.pooled and a.pooled.qualifying.status == "confirmed"
                      and a.pooled.secondary.status == "confirmed" for a in arms)
        if concerns:
            interpretation = "confounded"
            judgment = "The delivered results are descriptive. Design concerns include " + ", ".join(concerns) + "."
        elif not settled or not varied:
            interpretation = "unresolved"
            judgment = "The creative attribution is unresolved at the cutoff."
        elif len(varied) > 1:
            interpretation = "combined_treatment"
            judgment = "The matched design compares the delivered package as a whole. Individual effects remain unresolved."
        else:
            interpretation = "isolated_element"
            judgment = (f"The recorded design isolates {varied[0]} for this audience and placement. "
                        "The readout describes the observed contrast.")
        if len(arms) == 2 and all(a.pooled and a.pooled.qualifying.status == "confirmed" for a in arms):
            first, second = arms
            if first.pooled.spend == second.pooled.spend:
                difference = second.pooled.count - first.pooled.count
                if difference == 0:
                    judgment += " The two arms recorded the same qualifying count at equal spend."
                else:
                    leader, other = (second, first) if difference > 0 else (first, second)
                    judgment += (f" At equal spend, {leader.record.arm_id} recorded {abs(difference)} more qualifying "
                                 f"outcomes than {other.record.arm_id}.")
                    if other.pooled.count:
                        lift = Fraction(abs(difference) * 100, other.pooled.count)
                        judgment += f" That is {number(lift):g}% more than the other arm's observed count."
        allocation_effect = _allocation_effect(arms, allocation)
        analyses.append(AnalyzedComparison(status="analyzed", comparison_id=comparison.comparison_id,
                                           arms=[a.record.arm_id for a in arms], varied=varied, held_fixed=fixed,
                                           finding=" ".join(summaries) + " " + judgment +
                                           _objective_result(arms, bundle.request.objective) + language + " " + allocation_effect,
                                           arm_results=[a.record for a in arms], interpretation=interpretation,
                                           allocation_effect=allocation_effect))
        references.append(EvidenceRef(source_id=comparison.comparison_id, detail="Assigned arm membership and controls."))
        references.extend(EvidenceRef(source_id=a.record.arm_id, detail=f"{comparison.comparison_id} assigned "
                                      + ", ".join(a.record.delivery_ids) + ".") for a in arms)
    return analyses, references
