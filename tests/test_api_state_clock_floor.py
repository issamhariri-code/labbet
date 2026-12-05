"""Every StateStore clock consumer uses the verified effective clock floor."""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from ingestion.api_profiles import ProfileError, SourceProfile
from ingestion.api_state import StateRejected, StateStore


def profile(**changes):
    values = dict(source_id="clock-source", account_ref="synthetic", environment="test",
        endpoint="https://clock.invalid/query", credential_env="CLOCK_TEST_KEY",
        credential_version="v1", quota_scope="clock-scope", max_attempts_per_window=20,
        quota_window_seconds=60, max_concurrency=4)
    values.update(changes)
    return SourceProfile(**values)


class ClockFloorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "state.sqlite"
        self.store = StateStore(self.path)
        self.addCleanup(self.store.close)

    def one(self, sql, parameters=()):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(sql, parameters).fetchone()

    def floor(self, now=100):
        self.store.observe("floor-source", "healthy", now)

    def test_acquire_uses_floor_for_attempt_job_lease_and_quota_delay(self):
        value = profile(max_attempts_per_window=1)
        self.floor()
        lease = self.store.acquire(value, "first", 99.5, lease_seconds=10)
        self.assertEqual(lease.expires_at, 110)
        self.assertEqual(self.one("SELECT attempted_at,cost FROM attempts"), (100.0, 1))
        self.assertEqual(self.one("SELECT started_at,expires_at FROM jobs WHERE token=?",
                                  (lease.token,)), (100.0, 110.0))
        with self.assertRaisesRegex(StateRejected, "quota") as caught:
            self.store.acquire(value, "second", 99.75)
        self.assertEqual(caught.exception.retry_after_seconds, 60)

    def test_success_uses_floor_and_rejects_effectively_expired_lease(self):
        value = profile()
        expired = self.store.acquire(value, "expired", 90, lease_seconds=10)
        current = self.store.acquire(value, "current", 90, lease_seconds=20)
        self.floor()
        with self.assertRaisesRegex(StateRejected, "late_result"):
            self.store.success(expired, 99.5, rows=9)
        self.assertEqual(self.one("SELECT status,ended_at,rows_accepted FROM jobs WHERE token=?",
                                  (expired.token,)), ("running", None, 0))
        self.store.success(current, 99.5, rows=2, request_id="current")
        self.assertEqual(self.one("SELECT status,ended_at,rows_accepted FROM jobs WHERE token=?",
                                  (current.token,)), ("succeeded", 100.0, 2))
        self.assertEqual(self.one("SELECT last_success,accepted_rows,last_success_request_id "
                                  "FROM health WHERE source_id=?", (value.source_id,)),
                         (100.0, 2, "current"))

    def test_historical_finish_uses_floor_and_rejects_effectively_expired_lease(self):
        value = profile()
        expired = self.store.acquire(value, "expired", 90, lease_seconds=10)
        current = self.store.acquire(value, "current", 90, lease_seconds=20)
        self.floor()
        with self.assertRaisesRegex(StateRejected, "late_result"):
            self.store.finish_historical_read(expired, 99.5, accepted=True)
        self.store.finish_historical_read(current, 99.5, accepted=False)
        self.assertEqual(self.one("SELECT status,ended_at,category FROM jobs WHERE token=?",
                                  (expired.token,)), ("running", None, None))
        self.assertEqual(self.one("SELECT status,ended_at,category FROM jobs WHERE token=?",
                                  (current.token,)), ("failed", 100.0, "historical_read"))

    def test_failure_uses_floor_for_retry_circuit_job_and_health(self):
        value = profile(circuit_failure_threshold=1, circuit_reset_seconds=20)
        lease = self.store.acquire(value, "failed", 100)
        self.store.failure(lease, 99.5, category="transport", retry_after_seconds=30,
                           transient=True)
        self.assertEqual(self.one("SELECT status,ended_at,category FROM jobs WHERE token=?",
                                  (lease.token,)), ("failed", 100.0, "transport"))
        self.assertEqual(self.one("SELECT cooldown_until FROM scopes WHERE scope=?",
                                  (value.quota_scope,)), (130.0,))
        self.assertEqual(self.one("SELECT failures,open_until FROM circuits WHERE source_id=?",
                                  (value.source_id,)), (1, 120.0))
        self.assertEqual(self.one("SELECT changed_at,last_failure FROM health WHERE source_id=?",
                                  (value.source_id,)), (100.0, 100.0))

    def test_release_observe_success_and_storage_use_floor(self):
        value = profile()
        cancelled = self.store.acquire(value, "cancelled", 100)
        successful = self.store.acquire(value, "successful", 99.5)
        self.store.release(cancelled, 99.5)
        self.store.success(successful, 99.5, rows=1)
        self.store.record_storage_failure(value.source_id, "successful", 99.5)
        self.store.observe("observed-source", "stale", 99.5, category="no_data")
        self.assertEqual(self.one("SELECT status,ended_at FROM jobs WHERE token=?",
                                  (cancelled.token,)), ("cancelled", 100.0))
        self.assertEqual(self.one("SELECT status,ended_at FROM jobs WHERE token=?",
                                  (successful.token,)), ("succeeded", 100.0))
        self.assertEqual(self.one("SELECT last_success,last_storage_failure,storage_status "
                                  "FROM health WHERE source_id=?", (value.source_id,)),
                         (100.0, 100.0, "failed"))
        self.assertEqual(self.one("SELECT changed_at FROM health WHERE source_id='observed-source'"),
                         (100.0,))

    def test_credential_expiry_and_revocation_use_floor(self):
        value = profile()
        self.store.register_credential(value, secret="SYNTHETIC", expires_at=100)
        self.floor()
        with self.assertRaisesRegex(ProfileError, "credential_expired"):
            self.store.assert_credential_active(value.credential_identity,
                                                value.credential_version, 99.5)
        self.store.revoke_credential(value.source_id, value.credential_version, 99.5)
        self.assertEqual(self.one("SELECT revoked_at FROM credentials WHERE source_id=? AND version=?",
                                  (value.source_id, value.credential_version)), (100.0,))
        self.assertEqual(self.one("SELECT revoked_at FROM revocations WHERE source_id=? AND version=?",
                                  (value.source_id, value.credential_version)), (100.0,))

    def test_more_than_one_second_regression_stops_without_mutation(self):
        self.floor()
        with self.assertRaisesRegex(StateRejected, "clock_regression"):
            self.store.observe("rejected-source", "healthy", 98.999)
        self.assertIsNone(self.store.health("rejected-source"))
        self.assertEqual(self.one("SELECT value FROM settings WHERE name='clock_floor'"), ("100",))
        self.store.observe("boundary-source", "healthy", 99)
        self.assertEqual(self.one("SELECT changed_at FROM health WHERE source_id='boundary-source'"),
                         (100.0,))

    def test_failed_transaction_rolls_back_newer_clock_floor(self):
        value = profile(max_attempts_per_window=1)
        lease = self.store.acquire(value, "first", 100)
        self.store.release(lease, 100)
        with self.assertRaisesRegex(StateRejected, "quota"):
            self.store.acquire(value, "rejected", 100.5)
        self.assertEqual(self.one("SELECT value FROM settings WHERE name='clock_floor'"), ("100",))
        self.assertEqual(self.one("SELECT count(*) FROM attempts"), (1,))
        self.assertEqual(self.one("SELECT count(*) FROM jobs"), (1,))

    def test_false_commit_guard_rolls_back_floor_and_success_mutations(self):
        value = profile()
        lease = self.store.acquire(value, "guarded", 100)
        calls = []
        with self.assertRaisesRegex(StateRejected, "deadline"):
            self.store.success(lease, 100.5, rows=4,
                               commit_guard=lambda: calls.append("called") is None and False)
        self.assertEqual(calls, ["called"])
        self.assertEqual(self.one("SELECT value FROM settings WHERE name='clock_floor'"), ("100",))
        self.assertEqual(self.one("SELECT status,ended_at,rows_accepted FROM jobs WHERE token=?",
                                  (lease.token,)), ("running", None, 0))
        self.assertIsNone(self.store.health(value.source_id))

    def test_true_or_omitted_commit_guard_preserves_success_contract(self):
        value = profile()
        guarded = self.store.acquire(value, "guarded", 100)
        ordinary = self.store.acquire(value, "ordinary", 100)
        self.store.success(guarded, 100, rows=1, commit_guard=lambda: True)
        self.store.success(ordinary, 100, rows=2)
        self.assertEqual(self.store.health(value.source_id)["accepted_rows"], 3)
        invalid = self.store.acquire(value, "invalid", 100)
        with self.assertRaisesRegex(StateRejected, "invalid_commit_guard"):
            self.store.success(invalid, 100, commit_guard=True)
        self.assertEqual(self.one("SELECT status FROM jobs WHERE token=?", (invalid.token,)),
                         ("running",))


if __name__ == "__main__":
    unittest.main()
