"""Evaluate the published standalone and overlapping bundle forecasts as distinct scenarios."""

import re
from dataclasses import asdict, dataclass
from fractions import Fraction

from engine.arithmetic import metric, number, passes
from schemas import Metric
from tools.evidence_models import EvidenceBundle


@dataclass(frozen=True)
class ForecastLine:
    ad_id: str
    scope_id: str
    spend_usd: int
    qualifying: int
    installs: int
    uninstalls: int


def signed_forecasts(b: EvidenceBundle) -> list[Metric]:
    req = b.request
    text = req.question
    if "signed media plan offers" not in text.lower() or "bundle overlaps both standalone" not in text.lower():
        return []
    scopes = {s.scope_id: s for s in b.scopes if s.eligible}
    eligible = {(d.ad_id, scopes[d.scope_id].region): d.scope_id for d in b.client_deliveries if d.scope_id in scopes
                and sum(s.region == scopes[d.scope_id].region for s in scopes.values()) == 1}
    blocks = re.findall(r"spend \$(\d+) on (\w+) in ([\w -]+?) for (\d+) qualifying orders from "
                        r"(\d+) installs with (\d+) expected uninstalls?", text)
    bundle = re.search(r"bundle: spend \$(\d+) on ([\w -]+?) (\w+) for (\d+) qualifying orders and "
                       r"\$(\d+) on ([\w -]+?) (\w+) for (\d+)\. The bundle projects (\d+) uninstalls? "
                       r"from (\d+) ([\w -]+?) installs and (\d+) from (\d+) ([\w -]+?) installs", text)
    if len(blocks) != 2 or not bundle:
        return []
    standalone, bundled = [], []
    for price, ad, region, units, den, num in blocks:
        scope = eligible.get((ad, region))
        if not scope:
            return []
        standalone.append(ForecastLine(ad, scope, int(price), int(units), int(den), int(num)))
    for price, region, ad, units, num, den, cohort_region in (
        (bundle[1], bundle[2], bundle[3], bundle[4], bundle[9], bundle[10], bundle[11]),
        (bundle[5], bundle[6], bundle[7], bundle[8], bundle[12], bundle[13], bundle[14]),
    ):
        scope = eligible.get((ad, region))
        if not scope or region != cohort_region:
            return []
        bundled.append(ForecastLine(ad, scope, int(price), int(units), int(den), int(num)))
    if {(l.ad_id, l.scope_id) for l in standalone} != {(l.ad_id, l.scope_id) for l in bundled}:
        return []
    market_limit = re.search(r"([\d.]+)% uninstall cap in every funded market", text)
    caps = {(l.ad_id, l.scope_id): l for l in b.ad_limits}
    metrics = []
    for name, lines in (("first standalone", standalone[:1]), ("second standalone", standalone[1:]),
                        ("both standalones", standalone), ("overlapping bundle", bundled)):
        if any(l.installs == 0 or l.uninstalls > l.installs for l in lines):
            continue
        total = sum(l.spend_usd for l in lines)
        counts = sum(l.qualifying for l in lines)
        rate = Fraction(sum(l.uninstalls for l in lines) * 100, sum(l.installs for l in lines))
        sources = [req.case_id]
        cap_checks = []
        for line in lines:
            scope = scopes[line.scope_id]
            limit = caps.get((line.ad_id, line.scope_id))
            sources.extend([line.ad_id, scope.scope_id])
            if limit:
                sources.append(limit.limit_id)
            applicable = [v for v in (scope.max_spend_usd, limit.max_spend_usd if limit else None) if v is not None]
            cap_checks.append({"scope_id": scope.scope_id, "caps_usd": [str(v) for v in applicable],
                               "fits_caps": all(line.spend_usd <= v for v in applicable)})
        market_pass = None if not market_limit else all(
            Fraction(l.uninstalls * 100, l.installs) <= Fraction(market_limit[1]) for l in lines)
        inputs = {"option": name, "lines": [asdict(l) for l in lines], "total_spend_usd": total,
                  "budget_usd": str(req.budget_usd), "fits_budget": total <= req.budget_usd, "cap_checks": cap_checks,
                  "projected_secondary_pct": number(rate), "account_limit_pct": str(req.secondary_limit_pct),
                  "meets_account_limit": passes(rate, req.secondary_operator, req.secondary_limit_pct),
                  "per_market_limit_pct": market_limit[1] if market_limit else None, "meets_market_limits": market_pass}
        metrics.append(metric("signed_booking_outcomes", counts, "count", "projected", sources, inputs))
    return metrics
