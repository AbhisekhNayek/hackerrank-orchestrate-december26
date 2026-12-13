"""Interpret explicit rollout authorization present in the request or signed notes."""

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from math import ceil, floor

from schemas import CampaignRequest
from tools.evidence_models import Ad, AdLimit


def cents(value: Decimal) -> int:
    return floor(value * 100)


@dataclass
class Authorization:
    allowed_ads: frozenset[str] | None = None
    denied_ads: frozenset[str] = frozenset()
    allowed_scopes: frozenset[str] | None = None
    groups: dict[frozenset[str], int] = field(default_factory=dict)
    reserve: int = 0
    minimum_rollout: int = 0
    minimum_outcomes: int = 0
    block_price: int | None = None
    fixed_only: bool = False
    max_choices: int | None = None
    signed_portfolio: bool = False
    require_live_audit: bool = False
    requires_clearance: bool = False
    unresolved: str | None = None


def parse_authorization(request: CampaignRequest) -> Authorization:
    q = request.question.casefold()
    auth = Authorization()
    named = re.search(r"\b(?:fund|book|run|use|roll out)(?: today's rollout (?:with|on))? only (ad_[\w-]+(?:"
                      r"(?:\s*,\s*|\s+and\s+)(?:and\s+)?ad_[\w-]+)*)", q)
    if named:
        auth.allowed_ads = frozenset(re.findall(r"\bad_[\w-]+", named[1]))
    auth.denied_ads = frozenset(re.findall(r"(?:do not|never)\s+(?:fund|book|run|use) (ad_[\w-]+)", q))
    scope_list = re.search(r"\b(?:fund|book|run|use|roll out)(?: today's rollout)? only in "
                           r"(scope_[\w-]+(?:(?:\s*,\s*|\s+and\s+)(?:and\s+)?scope_[\w-]+)*)", q)
    if scope_list:
        auth.allowed_scopes = frozenset(re.findall(r"\bscope_[\w-]+", scope_list[1]))
    minimum = re.search(r"require at least (\d+) confirmed outcomes", q)
    if minimum:
        auth.minimum_outcomes = int(minimum[1])
    reserve = re.search(r"\b(?:reserve|set aside|hold back|leave) \$(\d+(?:\.\d+)?) "
                        r"(?:unallocated|(?:of the budget )?for (?:the|a) (?:test|experiment|contingency|reserve))", q)
    if reserve:
        auth.reserve = ceil(Decimal(reserve[1]) * 100)
    rollout = re.search(r"\b(?:fund|spend|allocate|commit) at least \$(\d+(?:\.\d+)?) (?:on|to|for) "
                        r"(?:today's |the )?rollout\b", q)
    if rollout:
        auth.minimum_rollout = ceil(Decimal(rollout[1]) * 100)
    block = re.search(r"\bone more \$(\d+(?:\.\d+)?) block\b", q)
    if block:
        price = Decimal(block[1]) * 100
        if price != price.to_integral_value():
            auth.unresolved = "The indivisible price is specified below cent precision."
        else:
            auth.block_price = int(price)
    single = re.search(r"\b(?:at most|only|just) one (?:complete block|placement|booking|reservation|creative)\b", q)
    auth.fixed_only = bool(block or "no partial blocks" in q or "full-budget alternatives" in q)
    auth.max_choices = 1 if auth.fixed_only or single else None
    auth.signed_portfolio = "signed media plan offers" in q and "fixed booking options" in q
    auth.require_live_audit = "zero live-mode misroutes" in q or "clean live-mode audit" in q
    auth.requires_clearance = any(phrase in q for phrase in (
        "placement approval requires", "storefront image must run in full", "check the address visible",
        "signed storefront artwork clearance", "signed render",
        "signed placement conditions", "signed creative and destination conditions",
    ))
    if request.decision_deadline < request.as_of:
        auth.unresolved = "The request's authorization deadline has passed at the evidence cutoff."
    for match in re.finditer(r"shared cap covers (.*?)\.(?=\s|$)((?:\s*the shared cap .*?\.(?=\s|$))+)", q):
        group = frozenset(re.findall(r"\bad_[\w-]+", match[1]))
        history = re.findall(r"published and effective on (\d{4}-\d{2}-\d{2}) (?:was|is) \$(\d+(?:\.\d+)?)",
                             match[2])
        visible = [(date.fromisoformat(day), cents(Decimal(amount))) for day, amount in history
                   if date.fromisoformat(day) <= request.as_of]
        if not group or not visible:
            auth.unresolved = "A shared cap is required but no dated cap was available at cutoff."
            continue
        newest_day = max(day for day, _ in visible)
        amounts = {amount for day, amount in visible if day == newest_day}
        if len(amounts) != 1:
            auth.unresolved = "The applicable shared-cap amounts conflict."
            continue
        auth.groups[group] = amounts.pop()
    if "shared cap covers" in q and not auth.groups and auth.unresolved is None:
        auth.unresolved = "The shared cap could not be resolved from dated request terms."
    return auth


def clearance(ad: Ad, limit: AdLimit | None, auth: Authorization) -> tuple[str, str] | None:
    """Return a restriction whose compliance the catalog and note cannot establish."""
    reason = limit.reason.casefold() if limit else ""
    copy = (ad.ad_copy or "").casefold()
    cta = (ad.cta or "").casefold()
    if "caption-only placement" in reason:
        if ad.media_paths or cta != "install now" or not re.search(r"pickup|pick.up", copy):
            return "placement_incompatible", "The signed placement requires pickup copy, Install Now, and no media."
        return None
    if "requires the offer explanation in telugu body copy" in reason:
        if not re.search(r"[\u0c00-\u0c7f]", (ad.ad_copy or "")) or not ad.media_paths:
            return "placement_incompatible", "The signed Hyderabad placement requires Telugu offer copy and its served asset."
        return None
    if "signed off only the english body copy" in reason:
        if not copy or re.search(r"[^\x00-\x7f]", re.sub(r"[’“”–—]", "", copy)):
            return "placement_incompatible", "The signed placement requires English body copy."
        return None
    if "paid unit accepts exactly one image" in reason and (
        len(ad.media_paths) != 1 or not re.search(r"\.(?:jpg|jpeg|png)$", ad.media_paths[0], re.I)
    ):
        return "placement_incompatible", "The signed placement accepts exactly one still image."
    if auth.requires_clearance or any(word in reason for word in (
        "signed trafficking handoff", "artwork must", "approved presentation", "placement sign-off",
        "only cleared render", "current pickup card must", "shops can safely show", "live postal booth", "silent graphic cut",
        "full stack leatherette gallery", "exactly one image", "mobile video clearance", "consideration page uses",
        "direct-booking flight uses", "provider-monitoring follow-up only",
    )):
        return "placement_clearance_unverified", "The placement requires verification of the specific copy, asset, or served footage."
    return None
