"""Verify the archive image captured by an actual decision read."""
from decimal import Decimal
import unittest
from unittest.mock import patch
from uuid import uuid4

from psycopg.pq import TransactionStatus

import api_history_selection as selection
from api_history import HistoricalStream
from test_api_history import DAY_A, DAY_B, TIME_B, metadata
import test_api_history as history_fixture
from test_api_history import HistoryAssertions, contract


class VisibleDecisionInputTests(HistoryAssertions, unittest.TestCase):
    setUpClass = history_fixture.HistoricalReadPostgresTests.__dict__["setUpClass"]
    connect = history_fixture.HistoricalReadPostgresTests.__dict__["connect"]
    save = history_fixture.HistoricalReadPostgresTests.save

    def setUp(self):
        self.db = self.connect(autocommit=False)
        self.writer = self.connect(autocommit=False)
        self.addCleanup(self.db.close)
        self.addCleanup(self.writer.close)
        self.source = "decision-input-" + uuid4().hex
        self.c = contract(schema_version="fixture-visible-decision-v1")
        self.streams = (HistoricalStream(
            self.source, self.c.instrument_id, metadata(self.c), (DAY_A,)
        ),)

    def commit_during_selection(self, connection, *, streams, cutoff):
        self.assertLess(TIME_B, cutoff)
        self.assertEqual(self.writer.info.transaction_status, TransactionStatus.INTRANS)
        self.writer.commit()
        return self.select_original(connection, streams=streams, cutoff=cutoff)

    def capture_with_commit(self):
        self.select_original = selection.read_price_group_selection
        with patch.object(selection, "read_price_group_selection", self.commit_during_selection):
            return selection.capture_visible_price_selection(self.db, streams=self.streams)

    def test_received_before_decision_but_committed_after_snapshot_is_missing(self):
        self.writer.execute("SELECT 1")
        self.save("late-first", connection=self.writer)

        self.reject("historical_sessions_missing", self.capture_with_commit)
        self.assertEqual(self.db.info.transaction_status, TransactionStatus.IDLE)

        later = selection.capture_visible_price_selection(self.db, streams=self.streams)
        self.assertEqual(later.prices[0].prices[0].request_id, "late-first")

    def test_correction_in_new_snapshot_does_not_change_bound_decision(self):
        self.save("original", connection=self.writer)
        self.writer.execute("SELECT 1")
        self.save("correction", TIME_B, {DAY_A: "12", DAY_B: "13"}, connection=self.writer)

        original = self.capture_with_commit()
        later = selection.capture_visible_price_selection(self.db, streams=self.streams)
        reconstructed = selection.read_price_group_selection(
            self.db, streams=self.streams, cutoff=original.prices[0].cutoff
        )
        with self.connect() as restarted:
            replayed = selection.replay_price_group_selection(
                restarted, receipt=original.receipt, receipt_sha256=original.receipt_sha256
            )

        self.assertEqual(replayed, original)
        self.assertEqual(original.prices[0].prices[0].close_price, Decimal("10.50"))
        self.assertEqual(later.prices[0].prices[0].close_price, Decimal("12"))
        self.assertEqual(reconstructed.prices[0].prices[0].request_id, "correction")
        self.assertNotEqual(original.receipt_sha256, later.receipt_sha256)

    def test_capture_requires_its_own_transaction(self):
        with self.db.transaction():
            self.reject("decision_capture_connection_busy", selection.capture_visible_price_selection,
                        self.db, streams=self.streams)
        self.assertEqual(self.db.info.transaction_status, TransactionStatus.IDLE)
