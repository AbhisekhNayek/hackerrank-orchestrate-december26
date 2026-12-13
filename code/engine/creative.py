"""Select relevant case media and turn observed facts into creative proposals."""

import re
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from fractions import Fraction
from itertools import groupby
from pathlib import Path

from engine.allocation import AllocationResult
from schemas import CreativeRecommendation, EvidenceRef
from tools.creative_inspection import CreativeInspector, Inspection, Profile, Target
from tools.creative_media import VIDEO_TYPES, timestamp
from tools.evidence_models import Ad, EvidenceBundle

CREATIVE_TASK = re.compile(
    r"\b(?:actual copy|wording on the live ads|creative edit|follow-up|a/b|opening|artwork|"
    r"creative comparison|creative test|creative placement|caption|framing|creative handoff|"
    r"which .{0,30} can (?:run|go live)|test.{0,30}(?:line|copy|crop)|what should.{0,30}(?:visible|art)|"
    r"what exactly should we keep|new (?:creative|still|concept|image|ad)|timestamp|peer creative)\b", re.I)
PEER_TASK = re.compile(r"\b(?:peer|reference extract|idea from|set an engagement target|worth borrowing)\b", re.I)
NEW_CREATIVE = re.compile(r"\bnew (?:creative|still(?:-image)?|concept|image|ad)\b", re.I)
MOVING_MEDIA = re.compile(r"\b(?:opening|first shot|cut|video|played|playback|timestamp|footage|transition)\b", re.I)
AUDIO_TASK = re.compile(r"\b(?:audio|voice[- ]?over|spoken|narrat\w*|dialogue|without sound|what (?:is|was) said)\b", re.I)
TIME_CODE = re.compile(r"(?<![\d:])(\d{1,3}):([0-5]\d)(?:\.(\d{1,3}))?(?![\d:])")
SECONDS_RANGE = re.compile(r"\b(?:from |between )(\d+(?:\.\d+)?)\s*(?:to|and|[–-])\s*(\d+(?:\.\d+)?)\s*(?:s\b|seconds?\b)",
                           re.I)


@dataclass(frozen=True)
class CopyInspection:
    ad_id: str
    source: str
    copy: str | None
    opening_line: str | None
    cta: str | None
    language: str | None
    claims: list[str]
    offer_phrases: list[str]
    product_messages: list[str]


def inspect_copy(ad: Ad) -> CopyInspection:
    raw = ad.ad_copy
    clauses = [part.strip() for part in re.split(r"(?<=[.!?])\s+|\n+", raw or "") if part.strip()]
    text = (raw or "").casefold()
    language = None
    if re.search(r"[\u0c00-\u0c7f]", text):
        language = "Telugu"
    elif re.search(r"[\u0900-\u097f]", text):
        language = "Devanagari script"
    elif re.search(r"\b(?:puedes|prueba|obtén|obtenga|para tu|en tu|tus clientes|enlace de pago)\b", text):
        language = "Spanish cues"
    elif re.search(r"\b(?:the|your|this|from|you|with|for|check|get|shop|try)\b", text):
        language = "English cues"
    offers = [line for line in clauses if re.search(r"\b(?:free|save|discount|offer|cashback|promo(?:code)?|credit|"
                                                   r"incentive)\b|[%$£₹€]", line, re.I)]
    claims = [line for line in clauses if re.search(r"\b(?:can|can’t|will|works?|available|includes?|"
                                                   r"eligible|qualify|before|after|up to|only)\b", line, re.I)]
    return CopyInspection(ad.ad_id, ad.ad_source, raw, clauses[0] if clauses else None, ad.cta, language,
                          claims, offers, clauses[:4])


@dataclass
class CreativeReview:
    copies: list[CopyInspection] = field(default_factory=list)
    media: list[Inspection] = field(default_factory=list)
    recommendations: list[CreativeRecommendation] = field(default_factory=list)
    references: list[EvidenceRef] = field(default_factory=list)
    peer_use: str | None = None
    media_required: bool = False

    def trace(self) -> dict:
        return {"copy": [asdict(copy) for copy in self.copies],
                "media": [item.trace() for item in self.media], "peer_use": self.peer_use,
                "media_required": self.media_required,
                "recommendations": [item.model_dump(exclude_unset=True) for item in self.recommendations]}


def _times(text: str) -> set[int]:
    times = {int(m[1]) * 60000 + int(m[2]) * 1000 + int((m[3] or "").ljust(3, "0"))
             for m in TIME_CODE.finditer(text)}
    for low, high in SECONDS_RANGE.findall(text):
        start, end = int(Decimal(low) * 1000), int(Decimal(high) * 1000)
        if start < end:
            times.update((start, (start + end) // 2, end))
    return times


def _video_targets(bundle: EvidenceBundle, ad: Ad, path: str, card: int, notes: str) -> list[Target]:
    question = bundle.request.question
    segments = {}
    eligible = {s.scope_id for s in bundle.scopes if s.eligible}
    deliveries = {d.delivery_id: d for d in (*bundle.client_deliveries, *bundle.peer_deliveries) if d.ad_id == ad.ad_id}
    for delivery_id, records in groupby(sorted(bundle.video_segments, key=lambda r: r.delivery_id), key=lambda r: r.delivery_id):
        if delivery_id in deliveries:
            segments[delivery_id] = sorted(records, key=lambda r: r.segment_start_ms)
    requested = _times(question + " " + notes)
    include_audio = AUDIO_TASK.search(question + " " + notes) is not None
    detect_transitions = MOVING_MEDIA.search(question + " " + notes) is not None
    profiles = {}
    ordered = sorted(segments, key=lambda i: (deliveries[i].scope_id not in eligible, i))
    for delivery_id in ordered:
        ranges = []
        for row in segments[delivery_id]:
            if ranges and row.segment_start_ms <= ranges[-1][1]:
                start, end, rows = ranges[-1]
                ranges[-1] = (start, max(end, row.segment_end_ms), [*rows, row])
            else:
                ranges.append((row.segment_start_ms, row.segment_end_ms, [row]))
        for start, end, rows in ranges:
            segment_targets = [min(r.segment_start_ms + 200, (r.segment_start_ms + r.segment_end_ms) // 2)
                               for r in rows]
            interval_targets = [min(start + 800, (start + end) // 2), (start + end) // 2]
            targets = [*sorted(requested), start, *segment_targets, *interval_targets]
            profile = Profile(tuple(dict.fromkeys(targets))[:7], window_ms=(start, end),
                              include_audio=include_audio, detect_transitions=detect_transitions)
            profiles.setdefault(profile, []).append(delivery_id)
    if not profiles:
        defaults = (0, 750, 1500, 3000, 5000)
        profile = Profile(tuple(dict.fromkeys([*sorted(requested), *defaults]))[:7],
                          include_audio=include_audio, detect_transitions=detect_transitions)
        return [Target(ad.ad_id, path, card, tuple(deliveries), profile)]
    return [Target(ad.ad_id, path, card, tuple(ids), profile) for profile, ids in list(profiles.items())[:3]]


def _targets(bundle: EvidenceBundle, ads: list[Ad], notes_by_ad: dict[str, str]) -> list[Target]:
    targets = []
    for ad in ads:
        notes = notes_by_ad.get(ad.ad_id, "")
        crop = re.search(r"(?:display only the top|cleared render.*?top) (\d{1,3})%", bundle.request.question + " " + notes,
                         re.I)
        for card, path in enumerate(ad.media_paths, start=1):
            if Path(path).suffix.lower() in VIDEO_TYPES:
                targets.extend(_video_targets(bundle, ad, path, card, notes))
            else:
                ids = tuple(d.delivery_id for d in (*bundle.client_deliveries, *bundle.peer_deliveries) if d.ad_id == ad.ad_id)
                targets.append(Target(ad.ad_id, path, card, ids))
                if crop and ad.ad_source == "campaign":
                    targets.append(Target(ad.ad_id, path, card, ids, Profile(crop_top_pct=int(crop[1]))))
    return targets


def _lookups(bundle: EvidenceBundle, allocation: AllocationResult) -> tuple[list[Ad], list[Ad], bool]:
    q = bundle.request.question
    active = {s.scope_id for s in bundle.scopes if s.eligible}
    delivery_ads = {d.delivery_id: d.ad_id for d in (*bundle.client_deliveries, *bundle.peer_deliveries)}
    funded = [a.ad_variant_id for a in allocation.allocations]
    clearance = [c.ad_id for c in allocation.candidates if c.scope_id in active and
                 any(r.code == "placement_clearance_unverified" for r in c.reasons)]
    comparison = [delivery_ads[m.delivery_id] for t in bundle.comparisons for a in t.arms for m in a.members
                  if m.delivery_id in delivery_ads]
    eligible_ads = [d.ad_id for d in bundle.client_deliveries if d.scope_id in active]
    client = {a.ad_id: a for a in bundle.client_ads}
    named_ads = re.findall(r"\bad_\d+\b", q)
    by_video = [aid for aid in [*funded, *eligible_ads] if aid in client and
                any(Path(path).suffix.lower() in VIDEO_TYPES for path in client[aid].media_paths)]
    prioritize_video = bool(MOVING_MEDIA.search(q) and (not clearance or "timestamp" in q.lower()))
    ordered = list(dict.fromkeys([*named_ads, *clearance, *(by_video if prioritize_video else []),
                                  *funded, *comparison, *eligible_ads]))
    selected = [client[aid] for aid in ordered if aid in client][:4]
    refs = re.findall(r"\bdelivery_\d+\b", q)
    explicit_peer = {delivery_ads[i] for i in refs if i in delivery_ads and any(
        d.delivery_id == i for d in bundle.peer_deliveries)}
    peers = [a for a in bundle.peer_ads if a.ad_id in explicit_peer]
    if not refs and bundle.peer_ads:
        words = re.findall(r"\w+", q.casefold())
        phrases = {f"{a} {b}" for a, b in zip(words, words[1:])}
        def peer_rank(ad):
            caption = " ".join(re.findall(r"\w+", (ad.ad_copy or "").casefold()))
            return (-(ad.brand.casefold() in q.casefold()), -sum(p in caption for p in phrases), ad.ad_id)
        peers = [min(bundle.peer_ads, key=peer_rank)]
    peer_requested = bool(PEER_TASK.search(q) or explicit_peer)
    if not peer_requested:
        peers = []
    relevant = bool(CREATIVE_TASK.search(q) or clearance or peer_requested)
    return selected, peers, relevant


def _visual_detail(inspections: list[Inspection], ad_id: str, *, interval=None) -> tuple[Inspection, str, str] | None:
    for inspected in inspections:
        if inspected.target.ad_id != ad_id or inspected.observation is None:
            continue
        for part in inspected.observation.parts:
            detail = part.reading.visible_detail()
            if not detail or not detail.strip():
                continue
            if interval is not None and (part.timestamp_ms is None or not interval[0] <= part.timestamp_ms < interval[1]):
                continue
            if part.timestamp_ms is not None:
                reference = f"original {timestamp(part.timestamp_ms)}"
            elif inspected.target.profile.crop_top_pct:
                reference = f"top {inspected.target.profile.crop_top_pct}% crop preview"
            else:
                reference = f"image card {inspected.target.card}"
            return inspected, detail, reference
    return None


def _recommend(review: CreativeReview, bundle: EvidenceBundle, allocation: AllocationResult,
               selected: list[Ad], peers: list[Ad]) -> None:
    request = bundle.request
    question = request.question
    approved = {a.ad_variant_id for a in allocation.allocations}
    existing = next((ad for ad in selected if ad.ad_id in approved), selected[0])
    by_copy = {item.ad_id: item for item in review.copies}
    copy = by_copy[existing.ad_id]
    outcome = request.success_event.replace("_", " ")
    gate = f"Judge the proposal on {outcome} and {request.secondary_metric.replace('_', ' ')} {request.secondary_operator} {request.secondary_limit_pct}%."
    peer = peers[0] if peers else None
    visual_peer = _visual_detail(review.media, peer.ad_id) if peer else None
    peer_copy = by_copy[peer.ad_id] if peer else None
    peer_evidence = (visual_peer[1] if visual_peer else
                     (peer_copy.offer_phrases or [peer_copy.opening_line])[0] if peer_copy else None)
    if peer and peer_evidence:
        review.peer_use = "creative_inspiration"
        review.references.append(EvidenceRef(source_id=peer.ad_id, detail=f"Peer creative inspiration. {peer_evidence}"))
        if not re.search(r"\bdelivery_\d+\b", question):
            client_audiences = {s.audience for s in bundle.scopes if s.eligible}
            audiences = {s.scope_id: s.audience for s in bundle.peer_scopes}
            flights = [d for d in bundle.peer_deliveries if d.ad_id == peer.ad_id]
            if flights:
                flight = min(flights, key=lambda d: (audiences.get(d.scope_id) not in client_audiences,
                                                      -d.delivery_date.toordinal(), d.delivery_id))
                review.references.append(EvidenceRef(source_id=flight.delivery_id,
                    detail=f"{peer.brand} served {peer.ad_id} on {flight.delivery_date} to "
                           f"{audiences.get(flight.scope_id, 'an unspecified audience')}. "
                           "The peer flight provides creative context. Isolating a copy change requires matched offers and assigned arms."))
        if visual_peer:
            source = visual_peer[0].target.media_path
            review.references.append(EvidenceRef(source_id=source, detail=f"{visual_peer[2]} shows {peer_evidence}."))

    if NEW_CREATIVE.search(question) and copy.opening_line and copy.cta:
        scope = next((s for s in bundle.scopes if s.eligible), None)
        audience = f" for {scope.audience}" if scope else ""
        visible = _visual_detail(review.media, existing.ad_id)
        product_message = next((line for line in copy.product_messages if re.search(r"\b(?:drive|order|try|visit|shop)\b", line, re.I)),
                               copy.opening_line)
        scene = (f"Feature {visible[1]} in a single product-led still{audience}." if visible else
                 f"Create one product-led still{audience} that illustrates the message “{product_message}”")
        influence = ""
        if peer_evidence:
            if visual_peer:
                influence = f" Use the peer cue “{peer_evidence}” as inspiration for the framing."
            else:
                influence = (f" Borrow the direct invitation in the peer copy “{peer_evidence}” as a writing cue. "
                             "Keep the client's current offer terms.")
        ref = f"{existing.ad_id} catalog opening"
        if visible:
            ref = f"{ref}. {visible[0].target.media_path} {visible[2]}"
            review.references.append(EvidenceRef(source_id=visible[0].target.media_path,
                                                  detail=f"{visible[2]} shows {visible[1]}."))
        for metric in allocation.candidates:
            if metric.ad_id == existing.ad_id and metric.allocation_cents:
                count = metric.inputs.get("qualifying_outcomes")
                if count is not None:
                    review.references.append(EvidenceRef(source_id=metric.scope_id,
                        detail=f"The funded client creative had {count} confirmed qualifying outcomes in this scope."))
                break
        review.recommendations.append(CreativeRecommendation(
            ad_variant_id=None, element="new creative brief",
            proposed_change=(f"{scene} Keep the background uncluttered and set the headline in high-contrast text. "
                             f"Use “{copy.opening_line}” as the headline and “{copy.cta}” as the CTA.{influence}"),
            reference=ref, reason=gate, source_id=existing.ad_id))
    elif peer and peer_evidence:
        review.recommendations.append(CreativeRecommendation(
            ad_variant_id=existing.ad_id, element="peer-inspired opening",
            proposed_change=("Test the peer's presentation cue using the client's own approved offer, body copy and CTA."
                             if visual_peer else
                             "Test a shorter opening that states the client's approved benefit before explaining the next step."),
            reference=peer_evidence, reason=f"Use the peer creative as inspiration. {gate}", source_id=peer.ad_id))
    elif MOVING_MEDIA.search(question) and re.search(r"\b(?:opening|selector|timestamp|transition)\b", question, re.I):
        choices = {d.delivery_id: d.ad_id for d in bundle.client_deliveries}
        active = {s.scope_id for s in bundle.scopes if s.eligible}
        eligible_ids = {d.delivery_id for d in bundle.client_deliveries if d.scope_id in active}
        candidates = [ad.ad_id for ad in [existing, *selected] if any(
            seg.delivery_id in eligible_ids and choices.get(seg.delivery_id) == ad.ad_id for seg in bundle.video_segments)]
        segments = [s for s in bundle.video_segments if candidates and choices.get(s.delivery_id) == candidates[0] and
                    s.delivery_id in eligible_ids and s.cta_clicks is not None and s.playbacks_at_start > 0]
        ranked = sorted(segments, key=lambda r: (-Fraction(r.cta_clicks, r.playbacks_at_start),
                                                r.segment_start_ms, r.segment_report_id))
        for seg in ranked:
            interval = seg.segment_start_ms, seg.segment_end_ms
            aid = choices[seg.delivery_id]
            associated = [i for i in review.media if seg.delivery_id in i.target.delivery_ids]
            observed = _visual_detail(associated, aid, interval=interval)
            if observed and seg.segment_start_ms > 0:
                media, detail, reference = observed
                rate = float(Fraction(100 * seg.cta_clicks, seg.playbacks_at_start))
                review.references.extend((
                    EvidenceRef(source_id=media.target.media_path, detail=f"{reference} shows {detail}."),
                    EvidenceRef(source_id=seg.segment_report_id,
                                detail=f"{seg.cta_clicks} CTA clicks across {seg.playbacks_at_start} plays at segment start."),
                ))
                review.recommendations.append(CreativeRecommendation(
                    ad_variant_id=aid, element="video opening",
                    proposed_change=f"Test opening with the shot showing {detail}. Preserve the offer, copy and CTA.",
                    reference=reference, source_id=media.target.media_path,
                    reason=f"The segment recorded {rate:.2f} CTA clicks per 100 starts. Treat it as a test hypothesis. {gate}"))
                break
        if not review.recommendations and ranked and ranked[0].segment_start_ms > 0:
            seg = ranked[0]
            interval = f"{timestamp(seg.segment_start_ms)} to {timestamp(seg.segment_end_ms)}"
            review.references.append(EvidenceRef(source_id=seg.segment_report_id,
                detail=f"{seg.delivery_id} logged {seg.cta_clicks} CTA clicks from {seg.playbacks_at_start} "
                       f"segment starts in the original playback interval {interval}."))
            review.recommendations.append(CreativeRecommendation(
                ad_variant_id=choices[seg.delivery_id], element="opening shot test",
                proposed_change=f"Inspect the original {interval} interval before testing it as the opener. "
                                "Keep the rest of the edit, offer and CTA fixed.",
                reference="Timing from the delivery segment report. Shot content requires inspection.",
                reason=f"This interval led the reviewed segments in clicks per playback start. {gate}",
                source_id=seg.segment_report_id))
    if not review.recommendations:
        observed = _visual_detail(review.media, existing.ad_id)
        if observed:
            media, detail, reference = observed
            review.references.append(EvidenceRef(source_id=media.target.media_path, detail=f"{reference} shows {detail}."))
            review.recommendations.append(CreativeRecommendation(
                ad_variant_id=existing.ad_id, element="visible creative cue",
                proposed_change=f"Use {detail} as the control cue for a focused follow-up review.",
                reference=reference, source_id=media.target.media_path, reason=gate))
        elif copy.opening_line:
            draft = re.search(r"draft creative question is [‘\"'](.+?)[’\"']", question, re.I)
            change = (f"Test one opening variation that answers this brief: “{draft[1]}” Keep the current offer and CTA."
                      if draft else "Retain this catalog opening and its CTA as the control for the creative review.")
            review.recommendations.append(CreativeRecommendation(
                ad_variant_id=existing.ad_id, element="opening copy", proposed_change=change,
                reference=copy.opening_line, reason=gate, source_id=existing.ad_id))
    if AUDIO_TASK.search(question) and "without sound" not in question.casefold():
        for media in review.media:
            if media.target.ad_id != existing.ad_id or media.observation is None:
                continue
            speech = next((part for part in media.observation.parts
                           if part.audio_window_ms and part.reading.audio_transcript), None)
            if speech:
                start, end = speech.audio_window_ms
                evidence = f"original audio {timestamp(start)} to {timestamp(end)}"
                review.references.append(EvidenceRef(source_id=media.target.media_path,
                    detail=f"{evidence} contains the transcribed speech “{speech.reading.audio_transcript}”"))
                review.recommendations.append(CreativeRecommendation(
                    ad_variant_id=existing.ad_id, element="spoken copy",
                    proposed_change="Compare this spoken cue with the approved offer before editing the voice-over.",
                    reference=evidence, reason=gate, source_id=media.target.media_path))
                break
    if copy.opening_line:
        review.references.append(EvidenceRef(source_id=existing.ad_id, detail=f"Catalog opening “{copy.opening_line}”"))


def add_copy_treatment(review, proposal, question):
    """Attach the requested draft to its actual control ad and catalog sentence."""
    if not proposal or len(proposal.arms) != 2 or not re.search(
            r"testable sentence|sentence about verification|verification.message test", question, re.I):
        return
    control = re.fullmatch(r"Current (ad_[\w-]+) creative", proposal.arms[0])
    if not control:
        return
    copy = next((c for c in review.copies if c.ad_id == control[1] and c.source == "campaign"), None)
    if not copy or not copy.opening_line:
        return
    reference = next((line for line in copy.product_messages if re.search(r"check|verif", line, re.I)), copy.opening_line)
    review.recommendations.append(CreativeRecommendation(
        ad_variant_id=copy.ad_id, element=proposal.varied[0], proposed_change=proposal.arms[1],
        reference=reference, reason=proposal.decision_rule, source_id=copy.ad_id))
    review.references.append(EvidenceRef(source_id=copy.ad_id, detail=f"Control copy: {reference}"))


def review_creative(bundle: EvidenceBundle, allocation: AllocationResult, inspector: CreativeInspector | None) -> CreativeReview:
    review = CreativeReview(copies=[inspect_copy(ad) for ad in (*bundle.client_ads, *bundle.peer_ads)])
    selected, peers, relevant = _lookups(bundle, allocation)
    if not relevant:
        return review
    notes = {ad_id: " ".join(l.reason for l in bundle.ad_limits if l.ad_id == ad_id)
             for ad_id in {a.ad_id for a in selected}}
    delivery_ads = {d.delivery_id: d.ad_id for d in bundle.client_deliveries}
    for comparison in bundle.comparisons:
        for arm in comparison.arms:
            for member in arm.members:
                aid = delivery_ads.get(member.delivery_id)
                if aid in notes:
                    notes[aid] += " " + member.changed_element + " " + member.held_fixed
    targets = _targets(bundle, [*selected, *peers], notes)
    review.media_required = bool(targets and (MOVING_MEDIA.search(bundle.request.question) or re.search(
        r"\b(?:image|artwork|asset|render|screenshot|video|frame|photo|crop)\b", bundle.request.question, re.I)))
    review.media = (inspector.inspect(targets) if inspector else
                    [Inspection(target, "uninspected", "model_unavailable") for target in targets])
    if selected:
        _recommend(review, bundle, allocation, selected, peers)
    return review
