"""Provider-independent grouped history reads on the disposable PostgreSQL fixture."""
from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import unittest
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import api_history
from api_contracts import ApiFailure
from api_history import HistoricalStream, read_price_group_as_of, read_prices_as_of
import test_api_history as history_fixture
from test_api_client import contract


DAY_A, DAY_B, DAY_C = history_fixture.DAY_A, history_fixture.DAY_B, history_fixture.DAY_C
TIME_A, TIME_B, TIME_C = history_fixture.TIME_A, history_fixture.TIME_B, history_fixture.TIME_C
TICK = history_fixture.TICK


def stream(source, c, sessions=(DAY_A,)):
    return HistoricalStream(source, c.instrument_id, history_fixture.metadata(c), sessions)


def distinct_contract(base, *, symbol="SECOND", instrument="XSTO:SECOND"):
    close = datetime(2026, 9, 30, 17, 30, tzinfo=ZoneInfo("Europe/Stockholm"))
    return replace(base, symbol=symbol, instrument_id=instrument, exchange="XSTO", currency="SEK",
                   timezone="Europe/Stockholm", calendar_valid_from=DAY_B,
                   calendar_valid_until=DAY_B, sessions=((DAY_B, close),))


class HistoricalGroupInputTests(history_fixture.HistoryAssertions, unittest.TestCase):
    def reject(self, streams, cutoff=TIME_B):
        super().reject("invalid_historical_query", read_price_group_as_of, object(),
                       streams=streams, cutoff=cutoff)

    def test_stream_collection_type_count_and_element_are_checked_before_sql(self):
        c = contract(schema_version="fixture-group-v1")
        valid = stream("group-source", c)
        for value in ([], (), (object(),), (valid,) * (api_history.MAX_HISTORY_STREAMS + 1)):
            with self.subTest(value_type=type(value).__name__, count=len(value)):
                self.reject(value)

    def test_sessions_are_tuples_strictly_ordered_and_aggregate_bounded(self):
        c = contract(schema_version="fixture-group-v1")
        for days in ([], (), (TIME_A,), (DAY_A, DAY_A), (DAY_B, DAY_A)):
            with self.subTest(days=days):
                self.reject((stream("group-source", c, days),))
        first = tuple(date.fromordinal(i) for i in range(1, 5_001))
        second = tuple(date.fromordinal(i) for i in range(5_001, 10_002))
        self.reject((stream("group-a", c, first), stream("group-b", c, second)))

    def test_duplicate_identity_is_rejected_and_stream_is_frozen(self):
        c = contract(schema_version="fixture-group-v1")
        item = stream("group-source", c)
        self.reject((item, stream("group-source", c, (DAY_B,))))
        with self.assertRaises(FrozenInstanceError):
            item.source_id = "changed"


class _CountingCursor:
    def __init__(self, cursor, owner):
        object.__setattr__(self, "_cursor", cursor)
        object.__setattr__(self, "_owner", owner)

    def __enter__(self):
        self._cursor.__enter__()
        return self

    def __exit__(self, *args):
        return self._cursor.__exit__(*args)

    def __iter__(self):
        return iter(self._cursor)

    def __getattr__(self, name):
        return getattr(self._cursor, name)

    def __setattr__(self, name, value):
        if name in {"_cursor", "_owner"}:
            object.__setattr__(self, name, value)
        else:
            setattr(self._cursor, name, value)

    def execute(self, *args, **kwargs):
        self._owner.statements += 1
        return self._cursor.execute(*args, **kwargs)


class _CountingConnection:
    def __init__(self, connection):
        self.connection = connection
        self.statements = 0

    def transaction(self, *args, **kwargs):
        return self.connection.transaction(*args, **kwargs)

    def cursor(self, *args, **kwargs):
        return _CountingCursor(self.connection.cursor(*args, **kwargs), self)


class HistoricalGroupPostgresTests(history_fixture.HistoryAssertions, unittest.TestCase):
    # Reuse the private, marked PostgreSQL fixture without inheriting its test methods.
    setUpClass = history_fixture.HistoricalReadPostgresTests.__dict__["setUpClass"]
    connect = history_fixture.HistoricalReadPostgresTests.__dict__["connect"]
    save = history_fixture.HistoricalReadPostgresTests.save

    def setUp(self):
        self.db = self.connect()
        self.addCleanup(self.db.close)
        self.source = "history-group-" + uuid4().hex
        self.c = contract(schema_version="fixture-group-v1")

    def read_group(self, *streams, connection=None, cutoff=TIME_B):
        return read_price_group_as_of(self.db if connection is None else connection,
                                      streams=tuple(streams), cutoff=cutoff)

    def test_distinct_sources_symbols_metadata_and_calendars_keep_input_order_in_one_statement(self):
        second_source = "history-group-second-" + uuid4().hex
        third_source = "history-group-third-" + uuid4().hex
        second = distinct_contract(self.c)
        self.save("first", TIME_A, {DAY_A: "10.50"})
        self.save("second", TIME_B, {DAY_B: "20.25"}, source=second_source, c=second)
        self.save("third", TIME_A, {DAY_A: "29.75"}, source=third_source)
        requested = (stream(second_source, second, (DAY_B,)), stream(self.source, self.c),
                     stream(third_source, self.c))
        counted = _CountingConnection(self.db)
        result = read_price_group_as_of(counted, streams=requested, cutoff=TIME_C)
        self.assertEqual(counted.statements, 1)
        self.assertIs(type(result), tuple)
        self.assertEqual([v.source_id for v in result], [v.source_id for v in requested])
        self.assertEqual([(v.prices[0].symbol, v.prices[0].trade_date, v.prices[0].close_price)
                          for v in result],
                         [("SECOND", DAY_B, Decimal("20.25")),
                          (self.c.symbol, DAY_A, Decimal("10.50")),
                          (self.c.symbol, DAY_A, Decimal("29.75"))])
        self.assertEqual({v.cutoff for v in result}, {TIME_C})

    def test_shared_inclusive_cutoff_prevents_lookahead_then_admits_both_corrections(self):
        other_source = "history-group-other-" + uuid4().hex
        other = replace(self.c, symbol="OTHER", instrument_id="TESTX:OTHER")
        self.save("old-a", TIME_A, {DAY_A: "10.50"})
        self.save("old-b", TIME_A, {DAY_A: "20.50"}, source=other_source, c=other)
        receipt = TIME_B + timedelta(hours=2)
        self.save("new-a", TIME_B, {DAY_A: "11", DAY_B: "12"}, received=receipt)
        self.save("new-b", TIME_B, {DAY_A: "21", DAY_B: "22"}, received=receipt,
                  source=other_source, c=other)
        streams = (stream(self.source, self.c), stream(other_source, other))
        before = self.read_group(*streams, cutoff=receipt - TICK)
        exact = self.read_group(*streams, cutoff=receipt)
        self.assertEqual([v.prices[0].request_id for v in before], ["old-a", "old-b"])
        self.assertEqual([v.prices[0].request_id for v in exact], ["new-a", "new-b"])
        self.assertEqual([v.prices[0].close_price for v in exact], [Decimal("11"), Decimal("21")])

    def test_missing_or_corrupt_stream_rejects_the_whole_group(self):
        other_source = "history-group-other-" + uuid4().hex
        other = replace(self.c, symbol="OTHER", instrument_id="TESTX:OTHER")
        self.save()
        streams = (stream(self.source, self.c), stream(other_source, other))
        self.reject("historical_sessions_missing", self.read_group, *streams)
        saved = self.save("other", source=other_source, c=other)
        with self.db.transaction(force_rollback=True):
            self.db.execute("ALTER TABLE labbet_api.request_provenance DISABLE TRIGGER USER")
            self.db.execute("DELETE FROM labbet_api.request_provenance WHERE run_id=%s", (saved.run_id,))
            self.reject("provenance_integrity", self.read_group, *streams)

    def test_run_row_and_evidence_limits_are_shared_and_exact(self):
        other_source = "history-group-other-" + uuid4().hex
        other = replace(self.c, symbol="OTHER", instrument_id="TESTX:OTHER")
        first = self.save()
        second = self.save("other", source=other_source, c=other)
        streams = (stream(self.source, self.c), stream(other_source, other))
        evidence = self.db.execute("""SELECT sum(octet_length(m.canonical_document)
                    + octet_length(p.canonical_document))
            FROM labbet_api.ingestion_runs r
            JOIN labbet_api.request_provenance p USING(run_id)
            JOIN labbet_api.availability_manifests m USING(manifest_hash)
            WHERE r.run_id = ANY(%s)""", ([first.run_id, second.run_id],)).fetchone()[0]
        with patch.object(api_history, "MAX_HISTORY_RUNS", 2), \
             patch.object(api_history, "MAX_HISTORY_ROWS", 2), \
             patch.object(api_history, "MAX_HISTORY_EVIDENCE_BYTES", evidence):
            self.assertEqual(len(self.read_group(*streams)), 2)
        for field, limit in (("MAX_HISTORY_RUNS", 1), ("MAX_HISTORY_ROWS", 1),
                             ("MAX_HISTORY_EVIDENCE_BYTES", evidence - 1)):
            with self.subTest(field=field), patch.object(api_history, field, limit):
                self.reject("historical_read_limit", self.read_group, *streams)

    def test_separate_writer_commit_between_streams_stays_out_of_open_read_committed_statement(self):
        other_source = "history-group-other-" + uuid4().hex
        other = replace(self.c, symbol="OTHER", instrument_id="TESTX:OTHER")
        self.save("old-a")
        self.save("old-b", source=other_source, c=other)
        streams = (stream(self.source, self.c), stream(other_source, other))
        with self.connect(autocommit=False) as writer:
            reader_pid = self.db.execute("SELECT pg_backend_pid()").fetchone()[0]
            self.assertNotEqual(writer.execute("SELECT pg_backend_pid()").fetchone()[0], reader_pid)
            self.save("concurrent", TIME_B, {DAY_A: "21", DAY_B: "22"},
                      source=other_source, c=other, connection=writer)
            self.assertEqual(self.db.execute("""SELECT count(*) FROM labbet_api.ingestion_runs
                WHERE source_id=%s AND request_id='concurrent'""", (other_source,)).fetchone(), (0,))
            original = api_history._read_run
            calls = []

            def commit_between_streams(packet):
                if not calls:
                    writer.commit()
                calls.append(None)
                return original(packet)

            with self.db.transaction():
                self.db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                with patch.object(api_history, "_read_run", side_effect=commit_between_streams):
                    first = self.read_group(*streams)
                self.assertEqual(len(calls), 2)
                self.assertEqual([v.prices[0].request_id for v in first], ["old-a", "old-b"])
                second = self.read_group(*streams)
                self.assertEqual([v.prices[0].request_id for v in second], ["old-a", "concurrent"])

    def test_one_stream_matches_single_api_and_outer_savepoint_survives_success_and_failure(self):
        self.save()
        item = stream(self.source, self.c)
        self.assertEqual(self.read_group(item)[0], read_prices_as_of(
            self.db, source_id=item.source_id, instrument_id=item.instrument_id,
            metadata=item.metadata, sessions=item.sessions, cutoff=TIME_B))
        transient = "history-group-transient-" + uuid4().hex
        with self.connect() as observer:
            with self.db.transaction(force_rollback=True):
                self.save("transient", source=transient)
                transient_stream = stream(transient, self.c)
                self.assertEqual(self.read_group(transient_stream)[0].prices[0].request_id, "transient")
                missing = stream("history-group-missing-" + uuid4().hex, self.c)
                self.reject("historical_sessions_missing", self.read_group, transient_stream, missing)
                self.assertEqual(self.db.execute("SELECT 1").fetchone(), (1,))
                self.assertEqual(observer.execute("""SELECT count(*) FROM labbet_api.ingestion_runs
                    WHERE source_id=%s""", (transient,)).fetchone(), (0,))
            self.assertEqual(observer.execute("""SELECT count(*) FROM labbet_api.ingestion_runs
                WHERE source_id=%s""", (transient,)).fetchone(), (0,))

    def test_understated_row_count_loads_only_one_extra_revision_and_rejects_the_batch(self):
        saved = self.save("three-rows", TIME_C, {DAY_A: "11", DAY_B: "12", DAY_C: "13"})
        sizes = []
        read_packet = api_history._read_run

        def inspect_packet(packet):
            sizes.append(len(packet[-1]))
            return read_packet(packet)

        with self.db.transaction(force_rollback=True):
            self.db.execute("ALTER TABLE labbet_api.ingestion_runs DISABLE TRIGGER USER")
            self.db.execute("UPDATE labbet_api.ingestion_runs SET row_count=1 WHERE run_id=%s", (saved.run_id,))
            with patch.object(api_history, "_read_run", side_effect=inspect_packet):
                self.reject("provenance_integrity", self.read_group, stream(self.source, self.c), cutoff=TIME_C)
        self.assertEqual(sizes, [2])
