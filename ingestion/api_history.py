"""Audited daily prices available by a UTC reception cutoff in one archive snapshot."""
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from decimal import Decimal
from itertools import groupby
from uuid import uuid4

from psycopg.rows import tuple_row

from api_contracts import ApiFailure, SessionAvailability
from api_storage import (
    MAX_ROWS, _RUN_COLUMNS, _StoredRevision, _StoredRun, _decode_provenance_record,
    _digest, _identifier, _metadata, _verify_stored_run,
)


MAX_HISTORY_STREAMS = 8
MAX_HISTORY_SESSIONS = 10_000
MAX_HISTORY_RUNS = 1_024
MAX_HISTORY_ROWS = 100_000
MAX_HISTORY_EVIDENCE_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class HistoricalPrice:
    trade_date: date
    symbol: str
    open_price: Decimal
    high_price: Decimal
    low_price: Decimal
    close_price: Decimal
    volume: int
    observed_at: datetime
    received_at: datetime
    request_id: str
    batch_hash: str
    content_hash: str
    provenance_hash: str
    request_document: str = field(default="", repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class HistoricalPrices:
    source_id: str
    instrument_id: str
    contract_hash: str
    cutoff: datetime
    prices: tuple[HistoricalPrice, ...]


@dataclass(frozen=True, slots=True)
class HistoricalStream:
    source_id: str
    instrument_id: str
    metadata: dict
    sessions: tuple[date, ...]


# A packet holds the two documents once and the complete native, typed price
# rows for one run. The field list comes from the same record used by the
# single-request audit. PostgreSQL orders every array by the same unique date.
_REVISION_ARRAYS = ", ".join(
    f"array_agg(v.{field} ORDER BY v.trade_date)" for field in _StoredRevision._fields
)
_HISTORY_SQL = f"""
    WITH requested(stream_no, source_id, instrument_id, contract_hash, floor, days) AS (
        VALUES __REQUEST_ROWS__
    ), possible AS MATERIALIZED (
        SELECT q.stream_no, r.run_id, r.row_count FROM requested q
        JOIN labbet_api.ingestion_runs r ON r.source_id = q.source_id
          AND r.instrument_id = q.instrument_id AND r.contract_hash = q.contract_hash
        WHERE r.received_at <= %(cutoff)s
          AND (r.observed_at >= q.floor OR EXISTS (
              SELECT 1 FROM labbet_api.price_revisions older
              WHERE older.run_id = r.run_id AND older.trade_date = ANY(q.days)
          ))
        LIMIT %(run_probe)s
    ), budget AS (
        SELECT count(*) <= %(run_limit)s AND coalesce(sum(c.row_count), 0) <= %(row_limit)s
           AND coalesce(sum(coalesce(octet_length(m.canonical_document), 0)
                          + coalesce(octet_length(p.canonical_document), 0)), 0) <= %(byte_limit)s AS ok
        FROM possible c
        LEFT JOIN labbet_api.request_provenance p ON p.run_id = c.run_id
        LEFT JOIN labbet_api.availability_manifests m ON m.manifest_hash = p.manifest_hash
    ), eligible AS (
        SELECT possible.stream_no, possible.run_id FROM possible, budget WHERE budget.ok
        UNION ALL SELECT -1, NULL::uuid FROM budget WHERE NOT budget.ok
    )
    SELECT e.stream_no, {_RUN_COLUMNS}, p.manifest_hash, p.provenance_hash,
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
    ORDER BY e.stream_no, r.request_id COLLATE "C"
"""


def _read_run(packet):
    header_end = len(_StoredRun._fields)
    documents_end = header_end + 4
    run = _StoredRun(*packet[:header_end])
    documents = packet[header_end:documents_end]
    provenance = _decode_provenance_record(documents)
    columns = packet[documents_end:]
    revisions = [] if columns[0] is None else [
        _StoredRevision(*values) for values in zip(*columns, strict=True)
    ]
    _verify_stored_run(run, revisions, provenance)
    return run, revisions, documents[1], documents[3]


def _select_prices(cursor, days):
    observations = {}
    winners = {}
    for packet in cursor:
        run, revisions, proof_hash, request_document = _read_run(packet)
        observed = run.observed_at.astimezone(timezone.utc)
        received = run.received_at.astimezone(timezone.utc)
        for revision in revisions:
            day = revision.trade_date
            if day not in days:
                continue
            if proof_hash is None:
                raise ApiFailure("historical_provenance_required")

            identity = (day, observed)
            contents = (run.symbol, revision.content_hash)
            if observations.setdefault(identity, contents) != contents:
                raise ApiFailure("historical_observation_conflict")
            prior = winners.get(day)
            if prior is not None:
                if observed < prior.observed_at:
                    continue
                if observed == prior.observed_at and (received, run.request_id) >= (
                        prior.received_at, prior.request_id):
                    continue
            winners[day] = HistoricalPrice(
                day, run.symbol, revision.open_price, revision.high_price, revision.low_price,
                revision.close_price, revision.volume, observed, received, run.request_id,
                run.batch_hash, revision.content_hash, proof_hash, request_document,
            )
    if len(winners) != len(days):
        raise ApiFailure("historical_sessions_missing")
    return winners


def read_price_group_as_of(connection, *, streams, cutoff):
    """Read a bounded group in one database statement at one inclusive reception cutoff.

    Each stream declares its own sessions and metadata. All selected prices and their
    sibling revisions share one archive snapshot, including inside READ COMMITTED.
    A missing session, stream or invalid batch rejects the entire group.
    """
    if type(streams) is not tuple or not 1 <= len(streams) <= MAX_HISTORY_STREAMS:
        raise ApiFailure("invalid_historical_query")
    parameters = dict(run_probe=MAX_HISTORY_RUNS + 1, run_limit=MAX_HISTORY_RUNS,
        row_limit=MAX_HISTORY_ROWS, byte_limit=MAX_HISTORY_EVIDENCE_BYTES,
        row_probe=min(MAX_HISTORY_ROWS, MAX_ROWS) + 1)
    values, keys, identities = [], [], set()
    session_count = 0
    try:
        for i, stream in enumerate(streams):
            if type(stream) is not HistoricalStream:
                raise ValueError
            source = _identifier(stream.source_id, "source_id")
            instrument = _identifier(stream.instrument_id, "instrument_id")
            key = (source, instrument, _digest(_metadata(stream.metadata)))
            days = stream.sessions
            if type(days) is not tuple or not days:
                raise ValueError
            session_count += len(days)
            if (session_count > MAX_HISTORY_SESSIONS or key in identities
                    or any(type(day) is not date for day in days)
                    or any(a >= b for a, b in zip(days, days[1:]))):
                raise ValueError
            identities.add(key)
            keys.append(key)
            # Include every batch that could contain the earliest requested local day.
            floor_day = date.fromordinal(max(1, days[0].toordinal() - 1))
            parameters.update({f"source{i}": source, f"instrument{i}": instrument,
                               f"contract{i}": key[2], f"days{i}": list(days),
                               f"floor{i}": datetime.combine(floor_day, time.min, timezone.utc)})
            # Only the enumerate index enters SQL text. All caller data uses bound parameters.
            values.append(f"({i}, %(source{i})s::text, %(instrument{i})s::text, "
                          f"%(contract{i})s::text, %(floor{i})s::timestamptz, %(days{i})s::date[])")
        cutoff = SessionAvailability(streams[0].sessions[0], cutoff).not_before
    except (ValueError, TypeError, OverflowError, ApiFailure):
        raise ApiFailure("invalid_historical_query") from None
    parameters["cutoff"] = cutoff
    sql = _HISTORY_SQL.replace("__REQUEST_ROWS__", ", ".join(values))
    selected = {}
    with connection.transaction():
        with connection.cursor(name="price_history_" + uuid4().hex, binary=True,
                               row_factory=tuple_row) as cursor:
            cursor.itersize = 1
            cursor.execute(sql, parameters)
            for index, packets in groupby(cursor, key=lambda packet: packet[0]):
                if index == -1:
                    raise ApiFailure("historical_read_limit")
                days = streams[index].sessions
                winners = _select_prices((row[1:] for row in packets), frozenset(days))
                selected[index] = HistoricalPrices(*keys[index], cutoff, tuple(winners[day] for day in days))
    if len(selected) != len(streams):
        raise ApiFailure("historical_sessions_missing")
    return tuple(selected[i] for i in range(len(streams)))


def read_prices_as_of(connection, *, source_id, instrument_id, metadata, sessions, cutoff):
    """Read a single audited history using the same inclusive cutoff and evidence rules."""
    stream = HistoricalStream(source_id, instrument_id, metadata, sessions)
    return read_price_group_as_of(connection, streams=(stream,), cutoff=cutoff)[0]
