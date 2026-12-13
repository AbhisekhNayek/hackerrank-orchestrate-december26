"""Validate the CSV contract for a CampaignIQ run."""

import argparse
import csv
from pathlib import Path

from evaluation.contract import check_contract
from tools.csv_io import read_plans, read_requests


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", required=True, type=Path)
    parser.add_argument("--plans", required=True, type=Path)
    args = parser.parse_args()
    try:
        requests = read_requests(args.requests)
        errors = check_contract(requests, read_plans(args.plans))
    except (OSError, csv.Error, ValueError) as error:
        print(f"Could not validate the release CSV files ({type(error).__name__}).")
        return 1
    if errors:
        print(*errors, sep="\n")
        return 1
    print(f"CSV structure, coverage, and budget reconciliation passed for {len(requests)} cases.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
