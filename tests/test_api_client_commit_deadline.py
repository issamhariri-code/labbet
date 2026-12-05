"""A SQLite commit wait must not publish an API batch after its total deadline."""
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest

from api_client import ApiClient, FetchPolicy
from api_contracts import ApiFailure, DailyContract
from api_profiles import CredentialStore, SourceProfile
from api_state import StateStore
from api_transport import TransportResponse


NOW = datetime(2026, 9, 30, 21, tzinfo=timezone.utc)


def profile():
    return SourceProfile(source_id="commit-deadline", account_ref="fixture-account",
        environment="test", endpoint="https://commit-deadline.invalid/query",
        credential_env="FIXTURE_KEY", credential_version="v1",
        quota_scope="fixture-account", currency="USD", exchange="TESTX",
        timezone="UTC", schema_version="alphavantage-daily-v1",
        rights_verified=True, rights_review_date="2026-01-01",
        review_due_date="2027-01-01", max_attempts_per_window=100,
        circuit_failure_threshold=10)


def contract():
    return DailyContract(symbol="TEST", instrument_id="TESTX:TEST", currency="USD",
        exchange="TESTX", timezone="UTC", price_basis="raw",
        calendar_version="fixture-calendar-v1", calendar_valid_from=date(2026, 9, 29),
        calendar_valid_until=date(2026, 10, 2),
        sessions=tuple((date.fromisoformat(day), datetime.fromisoformat(day + "T20:00:00+00:00"))
                       for day in ("2026-09-29", "2026-09-30", "2026-10-01", "2026-10-02")))


def response():
    body = {"Meta Data": {"2. Symbol": "TEST", "3. Last Refreshed": "2026-09-30",
                          "5. Time Zone": "UTC"},
            "Time Series (Daily)": {"2026-09-30": {
                "1. open": "10.00", "2. high": "11.00", "3. low": "9.00",
                "4. close": "10.50", "5. volume": "1000"}}}
    return TransportResponse(200, {"content-type": "application/json"}, json.dumps(body).encode())


class CommitDeadlineTests(unittest.TestCase):
    def run_locked_commit(self, *, hold_seconds, total_seconds):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.sqlite"
            state = StateStore(path, busy_timeout_seconds=1.0)
            keys = CredentialStore(state)
            source = profile()
            keys.install(source, {"FIXTURE_KEY": "SYNTHETIC-COMMIT-KEY"})
            lock_acquired = threading.Event()
            release_lock = threading.Event()

            def hold_write_lock():
                db = sqlite3.connect(path, timeout=1, isolation_level=None)
                try:
                    db.execute("BEGIN IMMEDIATE")
                    lock_acquired.set()
                    self.assertTrue(release_lock.wait(timeout=2))
                    db.rollback()
                finally:
                    db.close()

            locker = threading.Thread(target=hold_write_lock)

            clock_origin = time.monotonic()
            wall = lambda: NOW.timestamp() + (time.monotonic() - clock_origin)
            original_success = state.success

            def success_after_lock(lease, wall_now, **kwargs):
                locker.start()
                self.assertTrue(lock_acquired.wait(timeout=1))
                threading.Timer(hold_seconds, release_lock.set).start()
                return original_success(lease, wall_now, **kwargs)

            state.success = success_after_lock
            client = ApiClient(state, keys,
                policy=FetchPolicy(total_seconds=total_seconds, socket_seconds=0.10, max_attempts=1),
                transport=lambda *args, **kwargs: response(),
                monotonic=time.monotonic, wall=wall,
                sleep=time.sleep, jitter=lambda: 0)
            started = time.monotonic()
            try:
                result = client.fetch(source, contract())
            except ApiFailure as error:
                result = error
            finally:
                locker.join(timeout=2)
            db = sqlite3.connect(path)
            try:
                active_jobs = db.execute(
                    "SELECT COUNT(*) FROM jobs WHERE status='running'"
                ).fetchone()[0]
                attempts = db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
                jobs = db.execute(
                    "SELECT status,category FROM jobs ORDER BY started_at"
                ).fetchall()
            finally:
                db.close()
            return (result, time.monotonic() - started, state.health(source.source_id),
                    active_jobs, attempts, jobs)

    def test_fetch_rejects_success_when_sqlite_commit_lock_crosses_deadline(self):
        result, elapsed, health, active_jobs, attempts, jobs = self.run_locked_commit(
            hold_seconds=0.70, total_seconds=0.30)

        self.assertIsInstance(result, ApiFailure)
        self.assertEqual(result.code, "deadline")
        self.assertGreaterEqual(elapsed, 0.60)
        self.assertIsNone(health["last_success"])
        self.assertEqual(health["category"], "deadline")
        self.assertEqual(active_jobs, 0)
        self.assertEqual(attempts, 1)
        self.assertEqual(jobs, [("failed", "deadline")])

    def test_fetch_accepts_success_when_sqlite_commit_lock_clears_before_deadline(self):
        result, elapsed, health, active_jobs, attempts, jobs = self.run_locked_commit(
            hold_seconds=0.10, total_seconds=0.70)

        self.assertEqual(result.source_id, "commit-deadline")
        self.assertLess(elapsed, 0.70)
        self.assertIsNotNone(health["last_success"])
        self.assertEqual(active_jobs, 0)
        self.assertEqual(attempts, 1)
        self.assertEqual(jobs, [("succeeded", None)])


if __name__ == "__main__":
    unittest.main()
