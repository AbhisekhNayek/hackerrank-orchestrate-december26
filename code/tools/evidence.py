import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from schemas import CampaignRequest


@dataclass(frozen=True)
class CaseScope:
    scope_id: str
    eligible: bool
    delivery_ids: tuple[str, ...]


class EvidenceStore:
    """Reads cases and dated client deliveries without changing the release."""

    def __init__(self, dataset: Path):
        self.dataset = dataset.resolve()

    def case_scopes(self, request: CampaignRequest) -> list[CaseScope]:
        def read_only(name: str) -> str:
            return (self.dataset / f"{name}.sqlite").as_uri() + "?mode=ro"

        with closing(sqlite3.connect(read_only("case_scopes"), uri=True)) as db:
            db.execute("ATTACH DATABASE ? AS deliveries", (read_only("delivery_report"),))
            db.execute("ATTACH DATABASE ? AS catalog", (read_only("ads"),))
            scopes = db.execute(
                "SELECT scope_id, eligible FROM case_scopes WHERE case_id = ? ORDER BY scope_id",
                (request.case_id,),
            ).fetchall()
            deliveries = {scope_id: [] for scope_id, _ in scopes}
            for scope_id, delivery_id in db.execute(
                """SELECT d.scope_id, d.delivery_id
                     FROM case_scopes AS s
                     JOIN deliveries.delivery_report AS d USING (scope_id)
                     JOIN catalog.ads AS a USING (ad_id)
                    WHERE s.case_id = ? AND a.campaign_id = ? AND a.ad_source = 'campaign'
                      AND d.delivery_date <= ?
                    ORDER BY d.delivery_id""",
                (request.case_id, request.campaign_id, request.as_of.isoformat()),
            ):
                deliveries[scope_id].append(delivery_id)
        return [CaseScope(scope_id, bool(eligible), tuple(deliveries[scope_id])) for scope_id, eligible in scopes]
