"""Inventory dates for the preregistered holdout without reading prices or scoring outcomes."""
import argparse
from copy import deepcopy
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import sys

import psycopg
from psycopg.pq import TransactionStatus

from inventory_first_backtest import load_experiment, schedule


def validation_window(design_path: Path, *, root: Path, approved_sha256: str) -> dict:
    wire = design_path.read_bytes()
    if sha256(wire).hexdigest() != approved_sha256:
        raise ValueError("validation_design_hash_mismatch")
    design = json.loads(wire)
    base_ref = design["base_experiment"]
    base_path = root / base_ref["path"]
    base_bytes = base_path.read_bytes()
    if sha256(base_bytes).hexdigest() != base_ref["sha256"]:
        raise ValueError("base_experiment_hash_mismatch")
    calendar_path = root / json.loads(base_bytes)["calendar"]["ref"]
    frozen = load_experiment(base_path, calendar_path, approved_sha256=base_ref["sha256"])
    base = frozen["plan"]
    period, challenger = design["decision_period"], design["challenger"]
    if (design["format"] != "labbet.backtest-validation-design.v1"
            or design["purpose"] != "preregistered_chronological_validation"
            or challenger["signal"] != base["strategy"]["signal"] or challenger["lag_sessions"] != 20
            or design["common_input"] != "21_consecutive_completed_sessions_before_each_decision"
            or design["reference_strategies"] != [base["strategy"]["version"], base["baseline"]["version"]]
            or period["selection"] != "first_30_trading_sessions_after_development" or period["count"] != 30):
        raise ValueError("unsupported_validation_design")
    calendar = json.loads(calendar_path.read_bytes())["sources"][0]["publication_calendar"]["sessions"]
    dates = [entry[0] for entry in calendar]
    first = dates.index(base["evaluation"]["last_decision_session"]) + 1
    holdout = dates[first:first + period["count"]]
    if len(holdout) != period["count"] or (holdout[0], holdout[-1]) != (period["first"], period["last"]):
        raise ValueError("validation_calendar_boundary_mismatch")
    study = deepcopy(base)
    study["strategy"].update(challenger)
    study["evaluation"].update(first_decision_session=period["first"], last_decision_session=period["last"])
    return dict(design=design, design_sha256=approved_sha256, archive=base["archive"], execution=base["execution"],
                reference_lag=base["strategy"]["lag_sessions"], calendar_version=base["calendar"]["version"],
                **schedule(study, calendar))


def coverage(window: dict, present: set[str]) -> dict:
    warmup = window["warmup_sessions"]
    decisions = window["decision_population"]
    required = window["required_sessions"]
    gaps = [day for day in required if day not in present]
    return dict(version=window["design"]["version"], design_sha256=window["design_sha256"],
                stage="archive_date_presence_only", required_sessions=required, warmup_sessions=warmup,
                warmup_present=sum(day in present for day in warmup), required_count=len(required),
                present_count=len(required)-len(gaps), missing_sessions=gaps,
                planned_decisions=len(decisions), outcome_dates_present=sum(d["session"] in present for d in decisions),
                missing_outcome_dates=[d["session"] for d in decisions if d["session"] not in present],
                decisions_with_complete_prior_inputs=sum(all(s in present for s in d["signal_sessions"])
                                                         for d in decisions),
                decisions_with_inputs_and_outcome=sum(all(s in present for s in [*d["signal_sessions"], d["session"]])
                                                      for d in decisions),
                status="missing_rows" if gaps else "dates_present_pending_revision_binding", scored_decisions=0)


def inspect_dates(connection, window: dict) -> dict:
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("expected_idle_connection")
    archive = window["archive"]
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        connection.execute("SET LOCAL statement_timeout = '10s'")
        connection.execute("SET LOCAL lock_timeout = '2s'")
        db, role, setting = connection.execute(
            "SELECT current_database(), current_user, current_setting('transaction_read_only')").fetchone()
        dates = connection.execute("""
            SELECT DISTINCT p.trade_date
            FROM labbet_api.price_revisions p JOIN labbet_api.ingestion_runs r ON r.run_id = p.run_id
            WHERE r.source_id = %s AND r.instrument_id = %s AND r.contract_hash = %s AND r.symbol = %s
              AND p.trade_date = ANY(%s::date[]) ORDER BY p.trade_date""",
            (archive["source_id"], archive["instrument_id"], archive["contract_hash"], archive["symbol"],
             [date.fromisoformat(d) for d in window["required_sessions"]])).fetchall()
    return dict(coverage(window, {d.isoformat() for d, in dates}), database=db, role=role, read_only=setting == "on")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--design", type=Path, required=True)
    parser.add_argument("--approved-sha256", required=True)
    args = parser.parse_args()
    try:
        frozen = validation_window(args.design, root=args.root, approved_sha256=args.approved_sha256)
        with psycopg.connect(connect_timeout=5) as connection:
            result = inspect_dates(connection, frozen)
    except (OSError, ValueError, TypeError, KeyError, IndexError, psycopg.Error) as error:
        print(json.dumps({"status": "rejected", "kind": type(error).__name__}), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
