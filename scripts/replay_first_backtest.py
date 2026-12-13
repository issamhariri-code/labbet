"""Replay the frozen ONDS development experiment against its authenticated local archive."""
import argparse
import json
from pathlib import Path
import sys

import psycopg

from api_contracts import ApiFailure
from inventory_first_backtest import describe_coverage, load_experiment, read_pinned_archive
from review.first_backtest import evaluate


def replay(connection, experiment: dict) -> dict:
    database, stored = read_pinned_archive(connection, experiment)
    coverage = describe_coverage(experiment, database, stored)
    return evaluate(experiment, coverage, stored)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--calendar", type=Path, required=True)
    parser.add_argument("--approved-sha256", required=True)
    args = parser.parse_args()
    try:
        frozen = load_experiment(args.plan, args.calendar, approved_sha256=args.approved_sha256)
        with psycopg.connect(connect_timeout=5) as connection:
            result = replay(connection, frozen)
    except ApiFailure as error:
        print(json.dumps({"status": "rejected", "code": error.code}), file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError, psycopg.Error) as error:
        print(json.dumps({"status": "rejected", "kind": type(error).__name__}), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
