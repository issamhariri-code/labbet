"""Canonical decision-input receipts for validated grouped archive selections."""
from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import hmac
import json
import re
from uuid import uuid4

import api_history
from api_contracts import ApiFailure
from api_history import (
    HistoricalPrice, HistoricalPrices, HistoricalStream, _REVISION_ARRAYS, _read_run,
    read_price_group_as_of,
)
from api_storage import MAX_ROWS, _RUN_COLUMNS, _digest, _metadata
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row


VERSION = "labbet.history-selection.v1"
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}\Z")
_TOP = {"version", "inclusive_cutoff_utc", "streams"}
_STREAM = {"source_id", "instrument_id", "contract_hash", "metadata", "sessions", "prices"}
_PRICE = {"trade_date", "request_id", "batch_hash", "row_hash", "provenance_hash"}
# A canonical row is below 640 bytes at the existing identifier/hash maxima;
# fixed stream metadata overhead is below 2 KiB. Keep input bounded by the
# existing 10,000-session model rather than the much larger DB evidence budget.
MAX_SELECTION_RECEIPT_BYTES = (
    api_history.MAX_HISTORY_SESSIONS * 640 + api_history.MAX_HISTORY_STREAMS * 2048 + 1024
)


_REPLAY_SQL = f"""
    WITH requested(run_no, source_id, instrument_id, contract_hash, request_id) AS (
        VALUES __REQUEST_ROWS__
    ), possible AS MATERIALIZED (
        SELECT q.run_no, r.run_id, r.row_count FROM requested q
        JOIN labbet_api.ingestion_runs r ON r.source_id = q.source_id
          AND r.instrument_id = q.instrument_id AND r.contract_hash = q.contract_hash
          AND r.request_id = q.request_id
        WHERE r.received_at <= %(cutoff)s
        LIMIT %(run_probe)s
    ), budget AS (
        SELECT count(*) = %(requested_runs)s AS complete,
          count(*) <= %(run_limit)s AND coalesce(sum(c.row_count), 0) <= %(row_limit)s
          AND coalesce(sum(coalesce(octet_length(m.canonical_document), 0)
                         + coalesce(octet_length(p.canonical_document), 0)), 0) <= %(byte_limit)s AS limits_ok
        FROM possible c
        LEFT JOIN labbet_api.request_provenance p ON p.run_id = c.run_id
        LEFT JOIN labbet_api.availability_manifests m ON m.manifest_hash = p.manifest_hash
    ), eligible AS (
        SELECT possible.run_no, possible.run_id FROM possible, budget
          WHERE budget.complete AND budget.limits_ok
        UNION ALL SELECT -1, NULL::uuid FROM budget WHERE NOT budget.limits_ok
        UNION ALL SELECT -2, NULL::uuid FROM budget WHERE budget.limits_ok AND NOT budget.complete
    )
    SELECT e.run_no, {_RUN_COLUMNS}, p.manifest_hash, p.provenance_hash,
           m.canonical_document, p.canonical_document, revisions.*
    FROM eligible e
    LEFT JOIN labbet_api.ingestion_runs r ON r.run_id = e.run_id
    LEFT JOIN labbet_api.request_provenance p ON p.run_id = e.run_id
    LEFT JOIN labbet_api.availability_manifests m ON m.manifest_hash = p.manifest_hash
    CROSS JOIN LATERAL (
        SELECT {_REVISION_ARRAYS} FROM (
            SELECT * FROM labbet_api.price_revisions WHERE run_id = e.run_id
            ORDER BY trade_date LIMIT LEAST(r.row_count + 1, %(row_probe)s)
        ) v
    ) revisions
    ORDER BY e.run_no
"""


@dataclass(frozen=True, slots=True)
class HistoricalSelection:
    prices: tuple[HistoricalPrices, ...]
    receipt: bytes
    receipt_sha256: str


def _failure(code="historical_selection_receipt_invalid"):
    raise ApiFailure(code)


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            _failure()
        result[key] = value
    return result


def _encode(document):
    try:
        return (json.dumps(document, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
    except (TypeError, ValueError, RecursionError):
        _failure()


def _instant(value):
    if type(value) is not str:
        _failure()
    try:
        parsed = datetime.fromisoformat(value)
        normalized = parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        _failure()
    if parsed.tzinfo is None or parsed.utcoffset() is None or value != normalized.isoformat(timespec="microseconds"):
        _failure()
    return normalized


def _day(value):
    if type(value) is not str:
        _failure()
    try:
        parsed = date.fromisoformat(value)
    except (ValueError, TypeError):
        _failure()
    if value != parsed.isoformat():
        _failure()
    return parsed


def _receipt(streams, prices):
    if type(streams) is not tuple or type(prices) is not tuple or len(streams) != len(prices):
        _failure("historical_selection_result_invalid")
    if not prices:
        _failure("historical_selection_result_invalid")
    cutoff = prices[0].cutoff.astimezone(timezone.utc)
    records = []
    for stream, selected in zip(streams, prices, strict=True):
        if type(stream) is not HistoricalStream or type(selected) is not HistoricalPrices:
            _failure("historical_selection_result_invalid")
        try:
            frozen_metadata = _metadata(stream.metadata)
        except (ValueError, TypeError):
            _failure("historical_selection_result_invalid")
        if (selected.source_id != stream.source_id or selected.instrument_id != stream.instrument_id
                or selected.cutoff.astimezone(timezone.utc) != cutoff
                or tuple(row.trade_date for row in selected.prices) != stream.sessions
                or _digest(frozen_metadata) != selected.contract_hash):
            _failure("historical_selection_result_invalid")
        records.append({
            "source_id": selected.source_id,
            "instrument_id": selected.instrument_id,
            "contract_hash": selected.contract_hash,
            "metadata": dict(frozen_metadata),
            "sessions": [day.isoformat() for day in stream.sessions],
            "prices": [{"trade_date": row.trade_date.isoformat(), "request_id": row.request_id,
                        "batch_hash": row.batch_hash, "row_hash": row.content_hash,
                        "provenance_hash": row.provenance_hash} for row in selected.prices],
        })
    raw = _encode({"version": VERSION, "inclusive_cutoff_utc": cutoff.isoformat(timespec="microseconds"),
                   "streams": records})
    if len(raw) > MAX_SELECTION_RECEIPT_BYTES:
        _failure("historical_selection_receipt_limit")
    return HistoricalSelection(prices, raw, hashlib.sha256(raw).hexdigest())


def read_price_group_selection(connection, *, streams, cutoff):
    """Select through the existing archive validator and bind the exact result."""
    if type(streams) is not tuple or not 1 <= len(streams) <= api_history.MAX_HISTORY_STREAMS:
        raise ApiFailure("invalid_historical_query")
    try:
        frozen = []
        for item in streams:
            if type(item) is not HistoricalStream:
                raise TypeError
            frozen.append(HistoricalStream(item.source_id, item.instrument_id,
                                           dict(_metadata(item.metadata)), item.sessions))
        frozen = tuple(frozen)
    except (AttributeError, TypeError, ValueError):
        raise ApiFailure("invalid_historical_query") from None
    prices = read_price_group_as_of(connection, streams=frozen, cutoff=cutoff)
    return _receipt(frozen, prices)



def capture_visible_price_selection(connection, *, streams):
    """Bind the exact archive visible when a decision read starts.

    The first SELECT pins a fresh PostgreSQL snapshot and records its
    statement start as the inclusive receipt cutoff. A later historical read
    at that timestamp is a reconstruction. Replay uses the returned receipt.
    """
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise ApiFailure("decision_capture_connection_busy")
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        with connection.cursor(row_factory=tuple_row) as cursor:
            cursor.execute("SELECT statement_timestamp(), pg_current_snapshot()")
            cutoff, _ = cursor.fetchone()
        return read_price_group_selection(connection, streams=streams, cutoff=cutoff)

def _decode(raw, expected_hash):
    if (type(raw) is not bytes or not 0 < len(raw) <= MAX_SELECTION_RECEIPT_BYTES
            or type(expected_hash) is not str or not _HASH.fullmatch(expected_hash)
            or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), expected_hash)):
        _failure()
    try:
        document = json.loads(raw.decode("ascii"), object_pairs_hook=_pairs,
                              parse_constant=lambda value: _failure())
    except (ValueError, RecursionError):
        _failure()
    if type(document) is not dict or set(document) != _TOP or document["version"] != VERSION:
        _failure()
    if _encode(document) != raw:
        _failure()
    cutoff = _instant(document["inclusive_cutoff_utc"])
    values = document["streams"]
    if type(values) is not list or not 1 <= len(values) <= api_history.MAX_HISTORY_STREAMS:
        _failure()
    streams = []
    total = 0
    identities = set()
    for item in values:
        if type(item) is not dict or set(item) != _STREAM:
            _failure()
        if (type(item["source_id"]) is not str or not _ID.fullmatch(item["source_id"])
                or type(item["instrument_id"]) is not str or not _ID.fullmatch(item["instrument_id"])
                or type(item["contract_hash"]) is not str or not _HASH.fullmatch(item["contract_hash"])
                or type(item["metadata"]) is not dict or type(item["sessions"]) is not list
                or type(item["prices"]) is not list):
            _failure()
        count = len(item["sessions"])
        total += count
        if (count == 0 or total > api_history.MAX_HISTORY_SESSIONS
                or len(item["prices"]) != count):
            _failure()
        try:
            metadata = _metadata(item["metadata"])
        except (ValueError, TypeError):
            _failure()
        identity = (item["source_id"], item["instrument_id"], item["contract_hash"])
        if identity in identities or _digest(metadata) != item["contract_hash"]:
            _failure()
        identities.add(identity)
        sessions = tuple(_day(value) for value in item["sessions"])
        if any(left >= right for left, right in zip(sessions, sessions[1:])):
            _failure()
        price_days = []
        for price in item["prices"]:
            if type(price) is not dict or set(price) != _PRICE:
                _failure()
            if (type(price["request_id"]) is not str or not _ID.fullmatch(price["request_id"])
                    or any(type(price[name]) is not str or not _HASH.fullmatch(price[name])
                           for name in ("batch_hash", "row_hash", "provenance_hash"))):
                _failure()
            price_days.append(_day(price["trade_date"]))
        if tuple(price_days) != sessions:
            _failure()
        streams.append(HistoricalStream(item["source_id"], item["instrument_id"],
                                        dict(metadata), sessions))
    return document, tuple(streams), cutoff


def _exact_runs(document):
    runs = {}
    for stream in document["streams"]:
        for price in stream["prices"]:
            key = (stream["source_id"], stream["instrument_id"],
                   stream["contract_hash"], price["request_id"])
            proof = (price["batch_hash"], price["provenance_hash"])
            entry = runs.setdefault(key, {"proof": proof, "rows": {}})
            if entry["proof"] != proof or price["trade_date"] in entry["rows"]:
                _failure()
            entry["rows"][price["trade_date"]] = price["row_hash"]
    if not runs:
        _failure()
    if len(runs) > api_history.MAX_HISTORY_RUNS:
        raise ApiFailure("historical_read_limit")
    return runs


def _read_exact_prices(connection, document, streams, cutoff):
    expected = _exact_runs(document)
    values = []
    parameters = {"cutoff": cutoff, "requested_runs": len(expected),
                  "run_probe": api_history.MAX_HISTORY_RUNS + 1,
                  "run_limit": api_history.MAX_HISTORY_RUNS,
                  "row_limit": api_history.MAX_HISTORY_ROWS,
                  "byte_limit": api_history.MAX_HISTORY_EVIDENCE_BYTES,
                  "row_probe": min(api_history.MAX_HISTORY_ROWS, MAX_ROWS) + 1}
    keys = list(expected)
    for index, (source, instrument, contract, request_id) in enumerate(keys):
        parameters.update({f"source{index}": source, f"instrument{index}": instrument,
                           f"contract{index}": contract, f"request{index}": request_id})
        values.append(f"({index}, %(source{index})s::text, %(instrument{index})s::text, "
                      f"%(contract{index})s::text, %(request{index})s::text)")
    sql = _REPLAY_SQL.replace("__REQUEST_ROWS__", ", ".join(values))
    audited = {}
    with connection.transaction():
        with connection.cursor(name="price_selection_" + uuid4().hex, binary=True,
                               row_factory=tuple_row) as cursor:
            cursor.itersize = 1
            cursor.execute(sql, parameters)
            for packet in cursor:
                index = packet[0]
                if index == -1:
                    raise ApiFailure("historical_read_limit")
                if index == -2 or type(index) is not int or index in audited or not 0 <= index < len(keys):
                    _failure("historical_selection_replay_mismatch")
                run, revisions, proof_hash, request_document = _read_run(packet[1:])
                key = keys[index]
                entry = expected[key]
                if ((run.source_id, run.instrument_id, run.contract_hash, run.request_id) != key
                        or (run.batch_hash, proof_hash) != entry["proof"]):
                    _failure("historical_selection_replay_mismatch")
                rows = {revision.trade_date.isoformat(): revision for revision in revisions}
                if any(day not in rows or rows[day].content_hash != row_hash
                       for day, row_hash in entry["rows"].items()):
                    _failure("historical_selection_replay_mismatch")
                audited[index] = (run, rows, proof_hash, request_document)
    if len(audited) != len(keys):
        _failure("historical_selection_replay_mismatch")

    selected = []
    run_indexes = {key: index for index, key in enumerate(keys)}
    for stream_doc, stream in zip(document["streams"], streams, strict=True):
        prices = []
        for price_doc in stream_doc["prices"]:
            key = (stream.source_id, stream.instrument_id, stream_doc["contract_hash"],
                   price_doc["request_id"])
            run, rows, proof_hash, request_document = audited[run_indexes[key]]
            revision = rows[price_doc["trade_date"]]
            prices.append(HistoricalPrice(
                revision.trade_date, run.symbol, revision.open_price, revision.high_price,
                revision.low_price, revision.close_price, revision.volume,
                run.observed_at.astimezone(timezone.utc), run.received_at.astimezone(timezone.utc),
                run.request_id, run.batch_hash, revision.content_hash, proof_hash, request_document))
        selected.append(HistoricalPrices(stream.source_id, stream.instrument_id,
                                         stream_doc["contract_hash"], cutoff, tuple(prices)))
    return tuple(selected)


def replay_price_group_selection(connection, *, receipt, receipt_sha256):
    """Revalidate the archive at the recorded inclusive cutoff and require exact selection bytes."""
    document, streams, cutoff = _decode(receipt, receipt_sha256)
    prices = _read_exact_prices(connection, document, streams, cutoff)
    replayed = _receipt(streams, prices)
    if (not hmac.compare_digest(replayed.receipt, receipt)
            or not hmac.compare_digest(replayed.receipt_sha256, receipt_sha256)):
        _failure("historical_selection_replay_mismatch")
    return replayed
