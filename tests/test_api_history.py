"""Receipt-cutoff and archive-integrity tests on a marked, disposable PostgreSQL."""
from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

import api_history
from api_availability import plan_daily_request
from api_contracts import ApiFailure, SessionAvailability, SourceAvailability
from api_history import read_prices_as_of
from api_provenance import RequestProvenance
from api_storage import persist_batch, read_request_provenance
from test_api_client import contract
import test_ingestion_role as role_fixture
import test_request_provenance_pipeline as pipeline_fixture


ROOT = Path(__file__).resolve().parents[1]
DAY_A, DAY_B, DAY_C = date(2026, 9, 29), date(2026, 9, 30), date(2026, 10, 1)
TIME_A = datetime(2026, 9, 29, 21, tzinfo=timezone.utc)
TIME_B, TIME_C = TIME_A + timedelta(days=1), TIME_A + timedelta(days=2)
TICK = timedelta(microseconds=1)


def metadata(c):
    return dict(currency=c.currency, market=c.exchange, market_timezone=c.timezone,
                price_basis=c.price_basis, schema_version=c.schema_version)


def batch(source, c, request_id, reference, closes, *, received=None, legacy=False):
    schedule = SourceAvailability(source, "archived-fixture-v1", c.fingerprint,
        tuple(SessionAvailability(day, close) for day, close in c.sessions))
    request = plan_daily_request(c, reference)
    proof = RequestProvenance(c, schedule, request, "c" * 64)
    rows = [(c.symbol, day, Decimal("10"), Decimal("30"), Decimal("5"), Decimal(price),
             9_007_199_254_740_993) for day, price in closes.items()]
    return dict(source_id=source, instrument_id=c.instrument_id, symbol=c.symbol,
        request_id=request_id, observed_at=dict(c.sessions)[request.sessions[-1]],
        received_at=reference if received is None else received, config_version=proof.config_version,
        payload_hash=hashlib.sha256(str(rows).encode()).hexdigest(), metadata=metadata(c),
        rows=rows, provenance=None if legacy else proof)


def query(source, c, **changes):
    values = dict(source_id=source, instrument_id=c.instrument_id, metadata=metadata(c),
                  sessions=(DAY_A,), cutoff=TIME_B)
    return dict(values, **changes)


class HistoryAssertions:
    def reject(self, code, operation, *args, **kwargs):
        with self.assertRaises(ApiFailure) as caught:
            operation(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertIsNone(caught.exception.status)


class HistoricalQueryTests(HistoryAssertions, unittest.TestCase):
    def invalid(self, **changes):
        # Any attempt to start SQL on this object fails the test.
        self.reject("invalid_historical_query", read_prices_as_of, object(),
                    **query("source", contract(), **changes))

    def test_explicit_timezone_required_and_nonexistent_wall_time_rejected(self):
        for instant in (None, TIME_B.date(), TIME_B.replace(tzinfo=None),
                        datetime(2026, 3, 8, 2, 30, tzinfo=ZoneInfo("America/New_York"))):
            with self.subTest(instant=instant):
                self.invalid(cutoff=instant)

    def test_only_unique_ordered_bounded_date_tuple_is_accepted(self):
        for days in ((), [DAY_A], (TIME_A,), (DAY_A, DAY_A), (DAY_B, DAY_A),
                     (DAY_A,) * (api_history.MAX_HISTORY_SESSIONS + 1)):
            with self.subTest(size=len(days)):
                self.invalid(sessions=days)

    def test_stream_identifiers_and_metadata_checked_before_database_access(self):
        for changes in (dict(source_id=""), dict(instrument_id=" x"),
                        dict(metadata={}), dict(metadata=dict(metadata(contract()), price_basis="x"))):
            with self.subTest(field=tuple(changes)):
                self.invalid(**changes)


class HistoricalReadPostgresTests(HistoryAssertions, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = os.environ.get("LABBET_TEST_DSN")
        if not cls.dsn:
            raise unittest.SkipTest("LABBET_TEST_DSN required for historical PostgreSQL tests")
        config = conninfo_to_dict(cls.dsn)
        if config.get("dbname") != "labbet_api_test" or config.get("host") != "/pgsocket":
            raise RuntimeError("Private test database and socket required")
        with cls.connect() as conn:
            identity = conn.execute("""SELECT current_database(), inet_server_addr() IS NULL,
                current_setting('labbet.test_run_id', true), current_setting('listen_addresses')""").fetchone()
            marker = os.environ.get("LABBET_ROLE_TEST_RUN")
            if not marker or identity != ("labbet_api_test", True, marker, ""):
                raise RuntimeError("Unexpected PostgreSQL test server")
            conn.execute((ROOT / "sql/004_request_provenance.sql").read_text(encoding="utf8"))

    @classmethod
    def connect(cls, **options):
        options.setdefault("autocommit", True)
        return psycopg.connect(cls.dsn, connect_timeout=5, **options)

    def setUp(self):
        self.db = self.connect()
        self.addCleanup(self.db.close)
        self.source = "history-" + uuid4().hex
        self.c = contract(schema_version="fixture-daily-v1")

    def save(self, request_id="original", reference=TIME_A, closes=None, *, received=None,
             legacy=False, source=None, c=None, connection=None):
        closes = {DAY_A: "10.50"} if closes is None else closes
        values = batch(self.source if source is None else source, self.c if c is None else c,
                       request_id, reference, closes, received=received, legacy=legacy)
        return persist_batch(self.db if connection is None else connection, **values)

    def read(self, *, connection=None, **changes):
        return read_prices_as_of(self.db if connection is None else connection,
                                 **query(self.source, self.c, **changes))

    def test_inclusive_cutoff_to_one_microsecond_uses_receipt_not_close_or_reference(self):
        receipt = TIME_A + timedelta(minutes=23)
        self.save(received=receipt)
        for cutoff in (TIME_A - timedelta(hours=1), TIME_A, receipt - TICK):
            self.reject("historical_sessions_missing", self.read, cutoff=cutoff)
        exact = self.read(cutoff=receipt).prices
        self.assertEqual(exact, self.read(cutoff=receipt + TICK).prices)
        self.assertEqual((exact[0].observed_at, exact[0].received_at),
                         (TIME_A - timedelta(hours=1), receipt))

    def test_prices_and_evidence_match_independent_storage_values(self):
        saved = self.save()
        result = self.read()
        row = result.prices[0]
        expected = self.db.execute("""SELECT r.contract_hash, r.batch_hash, v.content_hash,
            p.provenance_hash FROM labbet_api.ingestion_runs r
            JOIN labbet_api.request_provenance p USING(run_id)
            JOIN labbet_api.price_revisions v USING(run_id) WHERE r.run_id=%s""",
            (saved.run_id,)).fetchone()
        self.assertEqual((result.contract_hash, row.batch_hash, row.content_hash, row.provenance_hash), expected)
        self.assertEqual((result.source_id, result.instrument_id, result.cutoff),
                         (self.source, self.c.instrument_id, TIME_B))
        self.assertEqual((row.request_id, row.symbol, row.open_price, row.high_price, row.low_price,
                          row.close_price, row.volume), ("original", self.c.symbol, Decimal("10"),
                         Decimal("30"), Decimal("5"), Decimal("10.50"), 9_007_199_254_740_993))
        self.assertIs(type(row.close_price), Decimal)
        with self.assertRaises(FrozenInstanceError):
            row.close_price = Decimal("11")

    def test_late_correction_changes_only_later_cutoff_even_when_current_points_ahead(self):
        self.save()
        receipt = TIME_B + timedelta(hours=2)
        corrected = self.save("correction", TIME_B, {DAY_A: "12.000001", DAY_B: "14"}, received=receipt)
        pointer = self.db.execute("""SELECT v.run_id FROM labbet_api.current_prices c
            JOIN labbet_api.price_revisions v USING (revision_id)
            WHERE c.source_id=%s AND c.trade_date=%s""", (self.source, DAY_A)).fetchone()
        self.assertEqual(str(pointer[0]), corrected.run_id)
        self.assertEqual(self.read(cutoff=receipt-TICK).prices[0].close_price, Decimal("10.50"))
        prices = self.read(cutoff=receipt, sessions=(DAY_A, DAY_B)).prices
        self.assertEqual([(p.trade_date, p.close_price, p.request_id) for p in prices],
                         [(DAY_A, Decimal("12.000001"), "correction"), (DAY_B, Decimal("14"), "correction")])

    def test_slow_older_observation_cannot_replace_a_newer_observation(self):
        self.save("newer", TIME_B, {DAY_A: "12", DAY_B: "13"})
        self.save("slow", TIME_A, received=TIME_C)
        self.assertEqual(self.read(cutoff=TIME_C).prices[0].request_id, "newer")

    def test_identical_observations_choose_earliest_receipt_then_lexical_id_in_both_orders(self):
        def replay(order):
            with self.db.transaction(force_rollback=True):
                for request_id in order:
                    self.save(request_id, received=TIME_A + (TICK if request_id == "a-late" else timedelta()))
                return self.read()
        first = replay(("z-first", "b-first", "a-late"))
        self.assertEqual(first, replay(("a-late", "b-first", "z-first")))
        self.assertEqual(first.prices[0].request_id, "b-first")

    def test_returns_all_requested_sessions_or_an_explicit_missing_error(self):
        self.save()
        self.reject("historical_sessions_missing", self.read, sessions=(DAY_A, DAY_B))
        self.reject("historical_sessions_missing", self.read, source_id="unused-source")

    def test_source_instrument_currency_and_price_basis_have_independent_histories(self):
        self.save()
        self.save("other-source", closes={DAY_A: "11"}, source="other-" + self.source)
        self.save("other-instrument", closes={DAY_A: "12"}, c=replace(self.c, instrument_id="TESTX:OTHER"))
        eur = replace(self.c, currency="EUR")
        adjusted = replace(self.c, price_basis="adjusted")
        self.save("eur", closes={DAY_A: "13"}, c=eur)
        self.save("adjusted", closes={DAY_A: "14"}, c=adjusted)
        for changes, request_id in (({}, "original"), (dict(source_id="other-" + self.source), "other-source"),
                (dict(instrument_id="TESTX:OTHER"), "other-instrument"), (dict(metadata=metadata(eur)), "eur"),
                (dict(metadata=metadata(adjusted)), "adjusted")):
            with self.subTest(request=request_id):
                self.assertEqual(self.read(**changes).prices[0].request_id, request_id)

    def test_archive_only_read_with_reopened_read_only_connection_and_changed_registry(self):
        self.save()
        original = self.read()
        with self.connect(options="-c default_transaction_read_only=on", row_factory=dict_row) as reader:
            with patch("api_adapters.daily_adapter_spec", side_effect=AssertionError("live registry used")):
                for zone in ("America/New_York", "Asia/Kathmandu", "Europe/Stockholm"):
                    reader.execute("SELECT set_config('TimeZone', %s, false)", (zone,))
                    local_cutoff = TIME_B.astimezone(ZoneInfo(zone))
                    self.assertEqual(self.read(connection=reader, cutoff=local_cutoff), original)

    def test_reader_still_works_with_current_table_absent(self):
        self.save()
        with self.db.transaction(force_rollback=True):
            self.db.execute("ALTER TABLE labbet_api.current_prices RENAME TO unused_history_pointer")
            self.assertEqual(self.read().prices[0].request_id, "original")

    def test_calendar_day_can_be_after_receipt_utc_date(self):
        day = date(2026, 10, 1)
        local_close = datetime(2026, 10, 1, 0, 30, tzinfo=ZoneInfo("Pacific/Kiritimati"))
        receipt = local_close + timedelta(minutes=2)
        self.c = replace(self.c, timezone="Pacific/Kiritimati", sessions=((day, local_close),))
        self.save(reference=receipt, closes={day: "10"})
        self.assertLess(receipt.astimezone(timezone.utc).date(), day)
        self.assertEqual(self.read(sessions=(day,), cutoff=receipt).prices[0].trade_date, day)

    def test_two_folds_of_same_wall_clock_time_select_different_receipts(self):
        zone = ZoneInfo("America/New_York")
        day = date(2026, 10, 30)
        close = datetime(2026, 10, 30, 16, tzinfo=zone)
        self.c = replace(self.c, timezone=zone.key, calendar_valid_from=day,
                         calendar_valid_until=date(2026, 11, 2), sessions=((day, close),))
        self.save(reference=close, closes={day: "10"}, received=datetime(2026, 11, 1, 6, tzinfo=timezone.utc))
        fold = datetime(2026, 11, 1, 1, 30, tzinfo=zone)
        self.reject("historical_sessions_missing", self.read, sessions=(day,), cutoff=fold)
        self.assertEqual(self.read(sessions=(day,), cutoff=fold.replace(fold=1)).prices[0].trade_date, day)

    def test_verified_legacy_for_requested_day_rejects_even_when_a_proven_row_exists(self):
        self.save()
        self.save("legacy", legacy=True)
        self.assertIsNone(read_request_provenance(self.db, source_id=self.source, request_id="legacy"))
        self.reject("historical_provenance_required", self.read)

    def test_legacy_observation_before_conservative_floor_cannot_hide_a_matching_row(self):
        values = batch(self.source, self.c, "legacy", TIME_B, {DAY_B: "10"}, legacy=True)
        values["observed_at"] = TIME_A - timedelta(days=4)
        persist_batch(self.db, **values)
        self.reject("historical_provenance_required", self.read, sessions=(DAY_B,))

    def test_unrelated_valid_legacy_session_does_not_block_an_archived_day(self):
        self.save("legacy", legacy=True)
        self.save("proved", TIME_B, {DAY_B: "13"})
        self.assertEqual(self.read(sessions=(DAY_B,)).prices[0].request_id, "proved")

    def test_missing_enabled_archive_is_integrity_error(self):
        saved = self.save()
        with self.db.transaction(force_rollback=True):
            self.db.execute("ALTER TABLE labbet_api.request_provenance DISABLE TRIGGER USER")
            self.db.execute("DELETE FROM labbet_api.request_provenance WHERE run_id=%s", (saved.run_id,))
            self.reject("provenance_integrity", self.read)

    def test_unrequested_sibling_row_is_included_in_full_batch_audit(self):
        saved = self.save("two", TIME_B, {DAY_A: "10", DAY_B: "13"})
        with self.db.transaction(force_rollback=True):
            self.db.execute("ALTER TABLE labbet_api.price_revisions DISABLE TRIGGER USER")
            self.db.execute("UPDATE labbet_api.price_revisions SET volume=42 WHERE run_id=%s AND trade_date=%s",
                            (saved.run_id, DAY_B))
            self.reject("provenance_integrity", self.read, sessions=(DAY_A,))

    def test_missing_all_revisions_of_new_run_cannot_fall_back_to_an_older_price(self):
        self.save()
        saved = self.save("newer", TIME_B, {DAY_A: "12", DAY_B: "13"})
        with self.db.transaction(force_rollback=True):
            self.db.execute("ALTER TABLE labbet_api.price_revisions DISABLE TRIGGER USER")
            self.db.execute("DELETE FROM labbet_api.current_prices WHERE source_id=%s", (self.source,))
            self.db.execute("DELETE FROM labbet_api.price_revisions WHERE run_id=%s", (saved.run_id,))
            self.reject("provenance_integrity", self.read)

    def test_corruption_received_after_cutoff_has_no_effect_on_earlier_read(self):
        self.save()
        future = self.save("future", TIME_B, {DAY_A: "12", DAY_B: "13"})
        with self.db.transaction(force_rollback=True):
            self.db.execute("ALTER TABLE labbet_api.request_provenance DISABLE TRIGGER USER")
            self.db.execute("DELETE FROM labbet_api.request_provenance WHERE run_id=%s", (future.run_id,))
            self.assertEqual(self.read(cutoff=TIME_B - TICK).prices[0].request_id, "original")
            self.reject("provenance_integrity", self.read, cutoff=TIME_B)

    def test_two_individually_valid_but_conflicting_archives_reject_even_with_newer_price(self):
        # Capture a second genuine run in isolation, then combine the two
        # archives to simulate contradictory imported history. All constraints
        # stay active. Only this synthetic test transaction sees both archives.
        tables = ("ingestion_runs", "request_provenance", "price_revisions")
        records = {}
        with self.db.transaction(force_rollback=True):
            saved = self.save("conflict", closes={DAY_A: "18.25"})
            for table in tables:
                records[table] = self.db.execute(
                    f"SELECT to_jsonb(t)::text FROM labbet_api.{table} t WHERE run_id=%s", (saved.run_id,)
                ).fetchone()[0]
        self.save()
        self.save("latest", TIME_B, {DAY_A: "12", DAY_B: "13"})
        with self.db.transaction(force_rollback=True):
            for table in tables:
                self.db.execute(f"INSERT INTO labbet_api.{table} "
                                f"SELECT * FROM jsonb_populate_record(NULL::labbet_api.{table}, %s::jsonb)",
                                (records[table],))
            self.assertIsNotNone(read_request_provenance(self.db, source_id=self.source, request_id="conflict"))
            self.reject("historical_observation_conflict", self.read, cutoff=TIME_A)
            self.reject("historical_observation_conflict", self.read, cutoff=TIME_B)

    def test_run_and_row_limits_reject_whole_query_only_after_inclusive_limit(self):
        self.save()
        self.save("next", TIME_B, {DAY_A: "12", DAY_B: "13"})
        with patch.object(api_history, "MAX_HISTORY_RUNS", 1):
            self.assertEqual(self.read(cutoff=TIME_B - TICK).prices[0].request_id, "original")
            self.reject("historical_read_limit", self.read)
        with patch.object(api_history, "MAX_HISTORY_ROWS", 2):
            self.reject("historical_read_limit", self.read)
        with patch.object(api_history, "MAX_HISTORY_RUNS", 2), patch.object(api_history, "MAX_HISTORY_ROWS", 3):
            self.assertEqual(self.read().prices[0].request_id, "next")

    def test_budget_counts_exact_document_bytes_even_when_a_manifest_is_shared(self):
        self.save()
        self.save("second-proof")
        proof = read_request_provenance(self.db, source_id=self.source, request_id="original")
        one = len(proof.manifest_document.encode()) + len(proof.request_document.encode())
        with patch.object(api_history, "MAX_HISTORY_EVIDENCE_BYTES", 2 * one):
            self.assertEqual(self.read().prices[0].request_id, "original")
        with patch.object(api_history, "MAX_HISTORY_EVIDENCE_BYTES", 2 * one - 1):
            self.reject("historical_read_limit", self.read)

    def test_disjoint_runs_before_possible_session_close_do_not_consume_budget(self):
        self.save()
        self.save("mid", TIME_B, {DAY_B: "13"})
        last_day = date(2026, 10, 2)
        last_time = TIME_C + timedelta(days=1)
        self.save("last", last_time, {last_day: "14"})
        with patch.object(api_history, "MAX_HISTORY_RUNS", 1):
            self.assertEqual(self.read(sessions=(last_day,), cutoff=last_time).prices[0].request_id, "last")

    def test_concurrent_commit_between_cursor_fetches_cannot_change_the_open_read(self):
        self.save()
        self.save("second-proof")
        with self.connect(autocommit=False) as writer:
            # Start the writer's outer transaction. persist_batch then releases
            # a savepoint and its changes stay invisible until the explicit commit.
            reader_pid = self.db.execute("SELECT pg_backend_pid()").fetchone()[0]
            self.assertNotEqual(writer.execute("SELECT pg_backend_pid()").fetchone()[0], reader_pid)
            self.save("concurrent", TIME_B, {DAY_A: "15", DAY_B: "13"}, connection=writer)
            self.assertEqual(self.db.execute("""SELECT count(*) FROM labbet_api.ingestion_runs
                WHERE source_id=%s AND request_id='concurrent'""", (self.source,)).fetchone(), (0,))
            original = api_history._read_run
            calls = []
            def commit_once(packet):
                if not calls:
                    writer.commit()
                calls.append(None)
                return original(packet)
            with self.db.transaction():
                self.db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                with patch.object(api_history, "_read_run", side_effect=commit_once):
                    self.assertEqual(self.read().prices[0].request_id, "original")
                self.assertEqual(len(calls), 2)
                self.assertEqual(self.read().prices[0].request_id, "concurrent")

    def test_success_and_failed_read_preserve_the_callers_outer_transaction(self):
        with self.connect() as observer:
            with self.db.transaction(force_rollback=True):
                self.save()
                self.assertEqual(self.read().prices[0].request_id, "original")
                self.reject("historical_sessions_missing", self.read, sessions=(DAY_C,))
                self.assertEqual(self.db.execute("SELECT 1").fetchone(), (1,))
                self.reject("historical_sessions_missing", self.read, connection=observer)
            self.reject("historical_sessions_missing", self.read, connection=observer)


class HistoricalReadRoleTests(HistoryAssertions, unittest.TestCase):
    def test_real_restricted_login_can_read_history_in_a_read_only_transaction(self):
        source = "history-role-" + uuid4().hex
        c = contract()
        with role_fixture.connect() as db:
            persist_batch(db, **batch(source, c, "role-request", TIME_A, {DAY_A: "10.50"}))
            with db.transaction():
                db.execute("SET TRANSACTION READ ONLY")
                self.assertEqual(db.execute("SELECT current_user").fetchone(), ("labbet_ingestion",))
                row = read_prices_as_of(db, **query(source, c)).prices[0]
                self.assertEqual((row.request_id, row.close_price), ("role-request", Decimal("10.5")))


class HistoricalPipelineTests(HistoryAssertions, unittest.TestCase):
    def test_tls_main_archive_to_price_cutoff(self):
        fixture = pipeline_fixture.RequestProvenancePipelineTests()
        fixture.setUpClass()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.tearDown)
        runtime = fixture.runtime(fixture.server(), "history")
        batches = []
        with fixture.capture_fetch(runtime[0], batches):
            result, _ = fixture.invoke([runtime])
        self.assertEqual(result, [None])
        saved, = batches
        c = saved.provenance.contract
        params = query(saved.source_id, c, sessions=(DAY_A, DAY_B), cutoff=saved.received_at)
        with fixture.real_connect(fixture.dsn, connect_timeout=5) as reader:
            self.reject("historical_sessions_missing", read_prices_as_of, reader,
                        **dict(params, cutoff=saved.received_at - TICK))
            prices = read_prices_as_of(reader, **params).prices
        self.assertEqual([(v.trade_date, v.close_price, v.volume) for v in prices],
                         [(DAY_A, Decimal("10.00"), 101), (DAY_B, Decimal("11.25"), 202)])
        self.assertEqual({v.request_id for v in prices}, {saved.request_id})
        self.assertEqual({v.provenance_hash for v in prices}, {saved.provenance.fingerprint})
