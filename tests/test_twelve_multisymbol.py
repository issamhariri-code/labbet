"""Fetch three synthetic series over real TLS, with shared credits and private PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import sqlite3
import ssl
import tempfile
import threading
import unittest
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict

import api_transport
from api_contracts import ApiFailure
from api_history import read_prices_as_of
from api_profiles import QuotaLimit
from api_state import StateRejected, StateStore
from api_storage import persist_batch
from api_validation import prepare_rows
from test_api_client import profile
from test_twelve_daily_contract import QUOTES, REFERENCE, ROOT, SEGMENTS, TICK, UTC, payload, plan, wire


FIXTURES = Path(__file__).parent / "fixtures"
SYMBOLS = tuple(SEGMENTS)
DAY = date(2026, 11, 19)


def metadata(c):
    return dict(currency=c.currency, market=c.exchange, market_timezone=c.timezone,
                price_basis=c.price_basis, schema_version=c.schema_version)


def store_response(connection, job, request_id, body, received):
    prices, observed = job.parse(body, received)
    proof = job.provenance
    c = proof.contract
    persist_batch(connection, source_id=proof.availability.source_id, instrument_id=c.instrument_id,
                  symbol=c.symbol, request_id=request_id, observed_at=observed, received_at=received,
                  config_version=proof.config_version, payload_hash=sha256(body).hexdigest(),
                  metadata=metadata(c), rows=prepare_rows(c.symbol, prices), provenance=proof)


class QuoteHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        query = parse_qs(urlsplit(self.path).query)
        symbol = query.get("symbol", [""])[0]
        if symbol not in self.server.targets or self.path != self.server.targets[symbol]:
            self.send_error(400)
            return
        self.server.arrived[symbol].set()
        if not self.server.release[symbol].wait(10):
            self.send_error(503)
            return
        body = self.server.responses[symbol]
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class FetchedSeriesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = os.environ.get("LABBET_TEST_DSN")
        if not cls.dsn:
            raise unittest.SkipTest("Requires marked isolated PostgreSQL")
        cfg = conninfo_to_dict(cls.dsn)
        if (cfg.get("dbname"), cfg.get("host")) != ("labbet_api_test", "/pgsocket"):
            raise RuntimeError("Requires private test database and socket")
        with psycopg.connect(cls.dsn, autocommit=True) as conn:
            marker = os.environ.get("LABBET_ROLE_TEST_RUN")
            identity = conn.execute("""SELECT current_database(), inet_server_addr() IS NULL,
                current_setting('labbet.test_run_id', true), current_setting('listen_addresses')""").fetchone()
            if not marker or identity != ("labbet_api_test", True, marker, ""):
                raise RuntimeError("Unexpected database identity")
            conn.execute((ROOT / "sql/004_request_provenance.sql").read_text(encoding="utf-8"))

    def setUp(self):
        self.source = "twelve-fixture-" + uuid4().hex
        self.conn = psycopg.connect(self.dsn, autocommit=True)
        self.addCleanup(self.conn.close)
        self.jobs = {s: plan(s, source=self.source) for s in SYMBOLS}

    def read(self, symbol, day=DAY, cutoff=REFERENCE):
        c = self.jobs[symbol].provenance.contract
        return read_prices_as_of(self.conn, source_id=self.source, instrument_id=c.instrument_id,
                                 metadata=metadata(c), sessions=(day,), cutoff=cutoff).prices[0]

    def fetch_three(self, bad=None):
        server = ThreadingHTTPServer(("127.0.0.1", 0), QuoteHandler)
        self.addCleanup(server.server_close)
        server.targets = {s: self.jobs[s].target for s in SYMBOLS}
        server.responses = {s: wire(payload(job)) for s, job in self.jobs.items()}
        if bad == "swapped":
            server.responses["ONDS"] = server.responses["AAPL"]
        elif bad == "same_segment":
            server.responses["MSFT"] = server.responses["AAPL"]
        elif bad == "throttled":
            server.responses["ONDS"] = wire(dict(status="error", code=429, message="fixture"))
        server.arrived = {s: threading.Event() for s in SYMBOLS}
        server.release = {s: threading.Event() for s in SYMBOLS}
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(FIXTURES / "server.pem", FIXTURES / "server.key")
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        origin = "https://localhost:" + str(server.server_port)
        transport = api_transport.TransportPolicy(origin, test_mode=True, ca_file=str(FIXTURES / "ca.pem"))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        dbfile = Path(temp.name) / "quota.sqlite"
        state = StateStore(dbfile)
        self.addCleanup(state.close)
        # This profile supplies only shared resource limits. No adapter is registered for Twelve.
        account = profile(source_id=self.source, quota_scope="fixture-account", max_concurrency=3,
                          max_attempts_per_window=8, extra_quota_limits=(QuotaLimit(800, 86400),))
        now = REFERENCE.timestamp()
        for n in range(5):
            earlier = state.acquire(account, "prior-" + str(n), now - 1)
            state.success(earlier, now - 1)

        def fetch(symbol):
            request_id = "fetch-" + symbol
            lease = state.acquire(account, request_id, now, cost=1)
            try:
                reply = api_transport.request(origin + self.jobs[symbol].target, policy=transport,
                                              timeout=12, total_timeout=14)
                with psycopg.connect(self.dsn, autocommit=True) as conn:
                    store_response(conn, self.jobs[symbol], request_id, reply.body, REFERENCE)
            except ApiFailure as error:
                state.failure(lease, now, category=error.code)
                return error.code
            state.success(lease, now, rows=2)
            return "accepted"

        outcomes = {}
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = {s: pool.submit(fetch, s) for s in SYMBOLS}
            try:
                for s in SYMBOLS:
                    self.assertTrue(server.arrived[s].wait(8), s)
                with closing(sqlite3.connect(dbfile)) as snapshot:
                    self.assertEqual(snapshot.execute("SELECT COUNT(*) FROM jobs WHERE status='running'").fetchone(), (3,))
                for s in reversed(SYMBOLS):
                    server.release[s].set()
                    outcomes[s] = futures[s].result(timeout=8)
            finally:
                for event in server.release.values():
                    event.set()
        self.assertEqual(tuple(outcomes), tuple(reversed(SYMBOLS)))
        with self.assertRaises(StateRejected) as rejected:
            state.acquire(account, "fourth-symbol", now)
        self.assertEqual(rejected.exception.code, "quota")
        with closing(sqlite3.connect(dbfile)) as snapshot:
            self.assertEqual(snapshot.execute("SELECT scope,COUNT(*),SUM(cost) FROM attempts GROUP BY scope").fetchall(),
                             [("fixture-account", 8, 8)])
            self.assertEqual(snapshot.execute("SELECT COUNT(*) FROM jobs WHERE status='running'").fetchone(), (0,))
        return outcomes

    def test_three_concurrent_https_responses_in_reverse_order_preserve_every_instrument_and_credit(self):
        self.assertEqual(self.fetch_three(), {s: "accepted" for s in SYMBOLS})
        for s in SYMBOLS:
            for day in (date(2026, 11, 18), DAY):
                row = self.read(s, day)
                self.assertEqual((row.symbol, row.close_price, row.volume, row.request_id),
                                 (s, Decimal(QUOTES[s][0] + 1), QUOTES[s][1], "fetch-" + s))
        self.assertEqual(len({self.read(s).provenance_hash for s in SYMBOLS}), 3)

    def check_partial(self, fault, error):
        self.assertEqual(self.fetch_three(fault), dict(ONDS=error, AAPL="accepted", MSFT="accepted"))
        with self.assertRaises(ApiFailure) as missing:
            self.read("ONDS")
        self.assertEqual(missing.exception.code, "historical_sessions_missing")
        self.assertEqual([self.read(s).symbol for s in ("AAPL", "MSFT")], ["AAPL", "MSFT"])
        rows = self.conn.execute("""SELECT symbol,COUNT(*) FROM labbet_api.ingestion_runs
                                WHERE source_id=%s GROUP BY symbol ORDER BY symbol""", (self.source,)).fetchall()
        self.assertEqual(rows, [("AAPL", 1), ("MSFT", 1)])

    def test_swapped_symbol_is_not_archived_and_other_instruments_survive(self):
        self.check_partial("swapped", "source_metadata_mismatch")

    def test_two_equities_on_the_same_segment_cannot_be_substituted(self):
        self.assertEqual(self.fetch_three("same_segment"),
                         dict(ONDS="accepted", AAPL="accepted", MSFT="source_metadata_mismatch"))
        with self.assertRaises(ApiFailure) as missing:
            self.read("MSFT")
        self.assertEqual(missing.exception.code, "historical_sessions_missing")
        self.assertEqual((self.read("AAPL").volume, self.read("ONDS").symbol), (QUOTES["AAPL"][1], "ONDS"))

    def test_http_success_with_one_provider_quota_error_still_costs_one_credit(self):
        self.check_partial("throttled", "rate_limited")

    def test_conflicting_same_session_observation_rolls_back_entire_fetch(self):
        job = self.jobs["ONDS"]
        data = payload(job)
        store_response(self.conn, job, "first", wire(data), REFERENCE)
        data["values"][0]["close"] = "10.25"
        with self.assertRaisesRegex(ValueError, "conflicting values"):
            store_response(self.conn, job, "later-receipt", wire(data), REFERENCE + TICK)
        self.assertEqual(self.read("ONDS", cutoff=REFERENCE + TICK).close_price, Decimal("11"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM labbet_api.ingestion_runs WHERE source_id=%s",
                                           (self.source,)).fetchone(), (1,))

    def test_next_snapshot_correction_visible_only_after_its_actual_receipt(self):
        first = self.jobs["ONDS"]
        store_response(self.conn, first, "first", wire(payload(first)), REFERENCE)
        second_ref = datetime(2026, 11, 23, 14, tzinfo=UTC)
        second = plan("ONDS", reference=second_ref, source=self.source)
        data = payload(second)
        self.assertEqual(data["values"][-1]["datetime"], DAY.isoformat())
        data["values"][-1]["close"] = "10.25"
        received = second_ref + timedelta(minutes=8)
        store_response(self.conn, second, "second", wire(data), received)
        before, after = self.read("ONDS", cutoff=received - TICK), self.read("ONDS", cutoff=received)
        self.assertEqual((before.close_price, before.request_id), (Decimal("11"), "first"))
        self.assertEqual((after.close_price, after.request_id, after.received_at),
                         (Decimal("10.25"), "second", received))

    def test_common_cutoff_excludes_late_symbol_even_after_all_three_have_been_stored(self):
        last = REFERENCE + timedelta(minutes=7)
        for symbol, job in self.jobs.items():
            received = last if symbol == "MSFT" else REFERENCE
            store_response(self.conn, job, "fetch-" + symbol, wire(payload(job)), received)
        for symbol in ("ONDS", "AAPL"):
            self.assertEqual(self.read(symbol, cutoff=last - TICK).symbol, symbol)
        with self.assertRaises(ApiFailure) as missing:
            self.read("MSFT", cutoff=last - TICK)
        self.assertEqual(missing.exception.code, "historical_sessions_missing")
        self.assertEqual(tuple(self.read(s, cutoff=last).symbol for s in SYMBOLS), SYMBOLS)
