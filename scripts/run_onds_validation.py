"""Bind verified Alpha revisions, then score the frozen ONDS chronological validation."""
import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys

import psycopg

from api_contracts import ApiFailure
from check_onds_validation import validation_window
from inventory_first_backtest import read_pinned_archive
from review.onds_validation import score_validation


def checked_json(path, expected):
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError("evidence_hash_mismatch")
    return json.loads(data)


def bind_inputs(connection, window, receipt):
    old = window["archive"]
    if (receipt["design_sha256"] != window["design_sha256"] or receipt["version"] != window["design"]["version"]
            or receipt["run_id"] == old["run_id"] or receipt["request_id"] == old["request_id"]
            or datetime.fromisoformat(receipt["received_at"]) <= datetime.fromisoformat(old["received_at"])):
        raise ValueError("invalid_validation_receipt")
    new = dict(old, run_id=receipt["run_id"], request_id=receipt["request_id"], row_count=receipt["rows"],
               batch_hash=receipt["batch_hash"], received_at=receipt["received_at"],
               config_version=receipt["config_version"], observed_at=receipt["observed_at"])
    first_db, first = read_pinned_archive(connection, {"plan": {"archive": old}})
    second_db, second = read_pinned_archive(connection, {"plan": {"archive": new}})
    if first_db != second_db or not first_db["read_only"]:
        raise ValueError("inconsistent_archive_database")
    warmup = set(window["warmup_sessions"])
    selected, refs = {}, {}
    for d in window["required_sessions"]:
        archive, rows = (old, first) if d in warmup else (new, second)
        if d in rows:
            selected[d] = rows[d]
            refs[d] = dict(run_id=archive["run_id"], received_at=archive["received_at"],
                           revision_sha256=rows[d].content_hash)
    common = warmup & first.keys() & second.keys()
    binding = dict(format="labbet.onds-holdout-binding.v1", design_sha256=window["design_sha256"],
                   base_sha256=window["design"]["base_experiment"]["sha256"],
                   database=first_db, warmup_archive=old, validation_archive=new, sessions=refs,
                   missing=[d for d in window["required_sessions"] if d not in selected],
                   warmup_shared_by_both_runs=len(common),
                   warmup_identical_ohlcv=sum(first[d].content_hash == second[d].content_hash for d in common),
                   warmup_identical_closes=sum(first[d].close_price == second[d].close_price for d in common))
    return binding, selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--design", type=Path, required=True)
    parser.add_argument("--design-sha256", required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--receipt-sha256", required=True)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--bind-only", action="store_true")
    selection.add_argument("--binding", type=Path)
    parser.add_argument("--binding-sha256")
    args = parser.parse_args()
    if bool(args.binding) != bool(args.binding_sha256):
        parser.error("--binding and --binding-sha256 must be used together")
    try:
        frozen = validation_window(args.design, root=args.root, approved_sha256=args.design_sha256)
        receipt = checked_json(args.receipt, args.receipt_sha256)
        expected = checked_json(args.binding, args.binding_sha256) if args.binding else None
        with psycopg.connect(connect_timeout=5) as conn:
            binding, bars = bind_inputs(conn, frozen, receipt)
        if args.bind_only:
            result = binding
        else:
            if expected != binding:
                raise ValueError("revision_selection_changed")
            result = score_validation(frozen, binding, bars)
            result["binding_sha256"] = args.binding_sha256
            result["acquisition_receipt_sha256"] = args.receipt_sha256
    except ApiFailure as error:
        print(json.dumps({"status":"rejected", "code":error.code}),file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError, psycopg.Error) as error:
        print(json.dumps({"status":"rejected", "kind":type(error).__name__}),file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
