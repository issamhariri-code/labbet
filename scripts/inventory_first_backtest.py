"""Verify the frozen first backtest's exact row needs against a pinned legacy batch."""
import argparse
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row

from api_contracts import ApiFailure
from api_storage import (
    _RUN_COLUMNS, _REVISION_COLUMNS, _StoredRevision, _StoredRun, _verify_stored_run,
)


def load_experiment(plan_path: Path, calendar_path: Path, *, approved_sha256: str) -> dict:
    wire = plan_path.read_bytes()
    if sha256(wire).hexdigest() != approved_sha256:
        raise ValueError("experiment_hash_mismatch")
    plan = json.loads(wire)
    if plan["format"] != "labbet.first-backtest.v1" or plan["mode"] != "retrospective_reconstruction":
        raise ValueError("unsupported_experiment")
    calendar_ref = plan["calendar"]
    calendar_bytes = calendar_path.read_bytes()
    if sha256(calendar_bytes).hexdigest() != calendar_ref["sha256"]:
        raise ValueError("calendar_hash_mismatch")
    calendar = json.loads(calendar_bytes)["sources"][0]["publication_calendar"]
    identity = (calendar["calendar_version"], calendar["exchange"], calendar["timezone"])
    if identity != (calendar_ref["version"], calendar_ref["exchange"], calendar_ref["timezone"]):
        raise ValueError("calendar_identity_mismatch")
    required = schedule(plan, calendar["sessions"])
    return {"plan_sha256": approved_sha256, "plan": plan, **required}


def schedule(plan: dict, sessions: list) -> dict:
    """Build the population from the calendar before considering any archive rows."""
    zone = ZoneInfo(plan["calendar"]["timezone"])
    lag = plan["strategy"]["lag_sessions"]
    policy = plan["execution"]
    if (type(lag) is not int or lag < 1 or policy["holding_sessions"] != 1
            or policy["entry_order"] != "market-on-open" or policy["exit_order"] != "market-on-close"
            or plan["strategy"]["signal"] != "previous_close_gt_lagged_close"
            or plan["baseline"]["signal"] != "long_on_every_eligible_decision"
            or plan["evaluation"]["shared_input_policy"] != "require_complete_signal_window"):
        raise ValueError("unsupported_experiment_policy")
    buffer_minutes = policy["submission_buffer_minutes"]
    if type(buffer_minutes) is not int or not 1 <= buffer_minutes <= 30:
        raise ValueError("invalid_submission_buffer")
    buffer = timedelta(minutes=buffer_minutes)
    decision_local = time.fromisoformat(policy["decision_local_time"])
    opening_local = time.fromisoformat(policy["opening_local_time"])
    if decision_local.tzinfo is not None or opening_local.tzinfo is not None:
        raise ValueError("expected_local_clock_time")
    days = tuple(date.fromisoformat(day) for day, _ in sessions)
    if days != tuple(sorted(set(days))):
        raise ValueError("calendar_sessions_unordered")
    first = date.fromisoformat(plan["evaluation"]["first_decision_session"])
    last = date.fromisoformat(plan["evaluation"]["last_decision_session"])
    if first not in days or last not in days or first > last:
        raise ValueError("experiment_window_outside_calendar")
    start, stop = days.index(first), days.index(last) + 1
    if start < lag + 1:
        raise ValueError("calendar_warmup_missing")

    population = []
    for index in range(start, stop):
        day = days[index]
        close = datetime.fromisoformat(sessions[index][1])
        decision = datetime.combine(day, decision_local, zone)
        opening = datetime.combine(day, opening_local, zone)
        if (close.utcoffset() is None or close.astimezone(zone).date() != day
                or not decision < opening - buffer < opening < close - buffer < close):
            raise ValueError("invalid_experiment_auction_window")
        signal = days[index - lag - 1:index]
        population.append(dict(
            session=day.isoformat(),
            decision_utc=decision.astimezone(timezone.utc).isoformat(),
            entry_order_cutoff_utc=(opening - buffer).astimezone(timezone.utc).isoformat(),
            modeled_entry_utc=opening.astimezone(timezone.utc).isoformat(),
            exit_order_cutoff_utc=(close - buffer).astimezone(timezone.utc).isoformat(),
            modeled_exit_utc=close.astimezone(timezone.utc).isoformat(),
            signal_sessions=[item.isoformat() for item in signal],
            lagged_close_session=signal[0].isoformat(),
            previous_close_session=signal[-1].isoformat(),
            outcome_session=day.isoformat(),
        ))
    return dict(
        warmup_sessions=[item.isoformat() for item in days[start - lag - 1:start]],
        required_sessions=[item.isoformat() for item in days[start - lag - 1:stop]],
        signal_sessions=sorted({item for row in population for item in row["signal_sessions"]}),
        decision_population=population,
    )


def read_pinned_archive(connection, experiment: dict) -> tuple[dict, dict[str, _StoredRevision]]:
    """Read and authenticate the complete pinned run in a fresh read-only snapshot."""
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise ApiFailure("inventory_connection_busy")
    expected = experiment["plan"]["archive"]
    with connection.transaction(), connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        cursor.execute("SET LOCAL statement_timeout = '10s'")
        cursor.execute("SET LOCAL lock_timeout = '2s'")
        cursor.execute("SET LOCAL TIME ZONE 'UTC'")
        cursor.execute("""SELECT current_database(), current_user, current_setting('transaction_read_only'),
            current_setting('server_version'), to_regclass('labbet_api.request_provenance') IS NOT NULL""")
        db, role, readonly, server_version, provenance_schema = cursor.fetchone()
        cursor.execute(f"SELECT {_RUN_COLUMNS} FROM labbet_api.ingestion_runs r "
                       "WHERE r.run_id=%s AND r.request_id=%s",
                       (expected["run_id"], expected["request_id"]))
        header = cursor.fetchone()
        if header is None:
            raise ApiFailure("inventory_run_missing")
        run = _StoredRun(*header)
        for key in ("source_id", "instrument_id", "symbol", "contract_hash", "batch_hash", "row_count"):
            if getattr(run, key) != expected[key]:
                raise ApiFailure("inventory_run_mismatch")
        if (run.received_at != datetime.fromisoformat(expected["received_at"])
                or run.contract_metadata != expected["metadata"]):
            raise ApiFailure("inventory_run_mismatch")
        if ("config_version" in expected and run.config_version != expected["config_version"]
                or "observed_at" in expected and run.observed_at != datetime.fromisoformat(expected["observed_at"])):
            raise ApiFailure("inventory_run_mismatch")
        cursor.execute(f"SELECT {_REVISION_COLUMNS} FROM labbet_api.price_revisions v "
                       "WHERE v.run_id=%s ORDER BY v.trade_date LIMIT %s",
                       (run.run_id, run.row_count + 1))
        revisions = [_StoredRevision(*row) for row in cursor.fetchall()]
        # The plan binds a legacy fingerprint whose verified batch predates the provenance schema.
        _verify_stored_run(run, revisions, None)

    database = dict(name=db, role=role, read_only=readonly == "on", server_version=server_version,
                    request_provenance_schema_present=provenance_schema)
    return database, {row.trade_date.isoformat(): row for row in revisions}


def describe_coverage(experiment: dict, database: dict, stored: dict) -> dict:
    """Map the verified revisions to every calendar opportunity without exposing prices."""
    expected = experiment["plan"]["archive"]
    requested = set(experiment["required_sessions"])
    signal_required = set(experiment["signal_sessions"])
    outcomes_required = {row["outcome_session"] for row in experiment["decision_population"]}
    receipt = datetime.fromisoformat(expected["received_at"]).astimezone(timezone.utc)
    receipts_in_time = 0
    population = []
    for row in experiment["decision_population"]:
        signals_missing = [day for day in row["signal_sessions"] if day not in stored]
        receipt_in_time = not signals_missing and receipt <= datetime.fromisoformat(row["decision_utc"])
        receipts_in_time += receipt_in_time
        population.append(dict(
            row, missing_signal_sessions=signals_missing,
            outcome_row_present=row["outcome_session"] in stored,
            signal_window_received_by_decision=receipt_in_time,
        ))
    present = sorted(requested & stored.keys())
    return {
        "experiment_version": experiment["plan"]["version"],
        "plan_sha256": experiment["plan_sha256"],
        "mode": experiment["plan"]["mode"],
        "database": database,
        "archive": dict(expected, integrity_verified=True, sessions=sorted(stored)),
        "required_sessions": experiment["required_sessions"],
        "warmup_sessions": experiment["warmup_sessions"],
        "signal_sessions": experiment["signal_sessions"],
        "present_sessions": present,
        "missing_sessions": sorted(requested - stored.keys()),
        "missing_signal_sessions": sorted(signal_required - stored.keys()),
        "missing_outcome_sessions": sorted(outcomes_required - stored.keys()),
        "stored_sessions_outside_experiment": sorted(stored.keys() - requested),
        "revision_refs": {day: stored[day].content_hash for day in present},
        "decisions": population,
        "planned_decisions": len(population),
        "signal_windows_received_by_decision": receipts_in_time,
        "same_snapshot_replay_evidence": "not_recorded_for_this_legacy_batch",
    }


def inventory(connection, experiment: dict) -> dict:
    database, stored = read_pinned_archive(connection, experiment)
    return describe_coverage(experiment, database, stored)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--calendar", type=Path, required=True)
    parser.add_argument("--approved-sha256", required=True)
    parser.add_argument("--plan-only", action="store_true")
    args = parser.parse_args()
    try:
        frozen = load_experiment(args.plan, args.calendar, approved_sha256=args.approved_sha256)
        if args.plan_only:
            result = frozen
        else:
            with psycopg.connect(connect_timeout=5) as connection:
                result = inventory(connection, frozen)
    except ApiFailure as error:
        print(json.dumps({"status": "rejected", "code": error.code}), file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, IndexError, psycopg.Error) as error:
        print(json.dumps({"status": "rejected", "kind": type(error).__name__}), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
