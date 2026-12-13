import csv
import json
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TextIO

from schemas import CSV_COLUMNS, CampaignPlan, CampaignRequest

JSON_COLUMNS = tuple(name for name in CSV_COLUMNS if name.endswith("_json"))


class CsvFormatError(ValueError):
    pass


def read_requests(path: Path) -> list[CampaignRequest]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        if tuple(reader.fieldnames or ()) != tuple(CampaignRequest.model_fields):
            raise CsvFormatError("Request CSV header does not match the release contract")
        requests = []
        seen = set()
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise CsvFormatError(f"Malformed request record on line {reader.line_num}")
            for optional in ("outcome_value_usd", "incentive_cost_usd"):
                if row[optional] == "":
                    row[optional] = None
            request = CampaignRequest.model_validate(row)
            if request.case_id in seen:
                raise CsvFormatError("Duplicate request case ID")
            seen.add(request.case_id)
            requests.append(request)
    return requests


def write_plans(handle: TextIO, plans: Iterable[CampaignPlan]) -> None:
    writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for plan in plans:
        row = plan.model_dump(mode="json", exclude_unset=True)
        for column in JSON_COLUMNS:
            row[column] = json.dumps(row[column], ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        writer.writerow(row)


def read_plans(path: Path) -> Iterator[CampaignPlan]:
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        if tuple(reader.fieldnames or ()) != CSV_COLUMNS:
            raise CsvFormatError("Plan CSV header does not match the published contract")
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise CsvFormatError(f"Malformed plan record on line {reader.line_num}")
            for column in (*JSON_COLUMNS, "unallocated_budget_usd"):
                row[column] = json.loads(row[column])
            yield CampaignPlan.model_validate_json(json.dumps(row, allow_nan=False))


@contextmanager
def atomic_text(path: Path) -> Iterator[TextIO]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", newline="", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            yield handle
            handle.close()
            temporary.replace(path)
        finally:
            handle.close()
            temporary.unlink(missing_ok=True)
