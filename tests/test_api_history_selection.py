"""Decision-input receipt and exact archive replay tests on disposable PostgreSQL."""
from dataclasses import replace
from datetime import timedelta
import hashlib
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

import api_history
import api_history_selection as selection
from api_contracts import ApiFailure
from api_history import HistoricalStream, read_price_group_as_of
from api_history_selection import read_price_group_selection, replay_price_group_selection
import test_api_history as history_fixture
import test_api_history_group as group_fixture


DAY_A, DAY_B = history_fixture.DAY_A, history_fixture.DAY_B
TIME_A, TIME_B, TIME_C = history_fixture.TIME_A, history_fixture.TIME_B, history_fixture.TIME_C


def stream(source, contract, sessions=(DAY_A,)):
    return HistoricalStream(source, contract.instrument_id, history_fixture.metadata(contract), sessions)


class SelectionReceiptInputTests(history_fixture.HistoryAssertions, unittest.TestCase):
    def test_oversized_stream_group_stops_before_metadata_or_database(self):
        item = stream("limit-check", history_fixture.contract())
        too_many = (item,) * (api_history.MAX_HISTORY_STREAMS + 1)
        with patch.object(selection, "_metadata", side_effect=AssertionError("metadata read")):
            self.reject("invalid_historical_query", read_price_group_selection, object(),
                        streams=too_many, cutoff=TIME_B)

    def test_invalid_numeric_field_has_controlled_receipt_error(self):
        raw = b'{"version":' + b"7" * 5000 + b"}"
        self.reject("historical_selection_receipt_invalid", replay_price_group_selection,
                    object(), receipt=raw, receipt_sha256=hashlib.sha256(raw).hexdigest())

    def test_invalid_hash_noncanonical_bytes_and_duplicate_fields_stop_before_database(self):
        documents = (
            (b'{}\n', "0" * 64),
            (b'{"version":"x"}\n', hashlib.sha256(b'{"version":"x"}\n').hexdigest()),
            (b'{"version":"x","version":"x"}\n',
             hashlib.sha256(b'{"version":"x","version":"x"}\n').hexdigest()),
        )
        for raw, digest in documents:
            with self.subTest(raw=raw):
                self.reject("historical_selection_receipt_invalid", replay_price_group_selection,
                            object(), receipt=raw, receipt_sha256=digest)


class HistoricalSelectionPostgresTests(history_fixture.HistoryAssertions, unittest.TestCase):
    setUpClass = history_fixture.HistoricalReadPostgresTests.__dict__["setUpClass"]
    connect = history_fixture.HistoricalReadPostgresTests.__dict__["connect"]
    save = history_fixture.HistoricalReadPostgresTests.save

    def setUp(self):
        self.db = self.connect()
        self.addCleanup(self.db.close)
        self.source = "history-selection-" + uuid4().hex
        self.c = history_fixture.contract(schema_version="fixture-selection-v1")

    def select(self, *streams, connection=None, cutoff=TIME_B):
        return read_price_group_selection(self.db if connection is None else connection,
                                          streams=tuple(streams), cutoff=cutoff)

    def test_canonical_versioned_receipt_binds_ordered_query_and_every_selected_proof(self):
        self.source = "history-selection-vector"
        other_source = "history-selection-vector-other"
        other = replace(self.c, symbol="OTHER", instrument_id="TESTX:OTHER")
        self.save("vector-a", TIME_A, {DAY_A: "10.50"})
        self.save("vector-b", TIME_B, {DAY_A: "20", DAY_B: "21"},
                  source=other_source, c=other)
        requested = (stream(other_source, other, (DAY_A, DAY_B)), stream(self.source, self.c))
        counted = group_fixture._CountingConnection(self.db)
        result = self.select(*requested, connection=counted, cutoff=TIME_C)
        self.assertEqual(counted.statements, 1)
        self.assertEqual(result.receipt_sha256, hashlib.sha256(result.receipt).hexdigest())
        document = json.loads(result.receipt)
        self.assertEqual(document["version"], selection.VERSION)
        self.assertEqual(document["inclusive_cutoff_utc"], TIME_C.isoformat(timespec="microseconds"))
        self.assertEqual([item["source_id"] for item in document["streams"]],
                         [other_source, self.source])
        self.assertEqual(document["streams"][0]["sessions"],
                         [DAY_A.isoformat(), DAY_B.isoformat()])
        expected = [(row.request_id, row.batch_hash, row.content_hash, row.provenance_hash)
                    for group in result.prices for row in group.prices]
        recorded = [(row["request_id"], row["batch_hash"], row["row_hash"], row["provenance_hash"])
                    for item in document["streams"] for row in item["prices"]]
        self.assertEqual(recorded, expected)
        self.assertNotIn(b'"close_price"', result.receipt)
        self.assertNotIn(b'"volume"', result.receipt)
        print("HISTORY_SELECTION_VECTOR=" + json.dumps({
            "receipt_utf8": result.receipt.decode("ascii"),
            "receipt_sha256": result.receipt_sha256}, sort_keys=True))

    def test_caller_metadata_mutation_during_read_cannot_change_bound_contract(self):
        self.save()
        item = stream(self.source, self.c)

        class MutatingConnection:
            def transaction(inner, *args, **kwargs):
                item.metadata["currency"] = "EUR"
                return self.db.transaction(*args, **kwargs)

            def cursor(inner, *args, **kwargs):
                return self.db.cursor(*args, **kwargs)

        recorded = self.select(item, connection=MutatingConnection())
        document = json.loads(recorded.receipt)
        self.assertEqual(item.metadata["currency"], "EUR")
        self.assertEqual(document["streams"][0]["metadata"]["currency"], "USD")
        self.assertEqual(document["streams"][0]["contract_hash"],
                         recorded.prices[0].contract_hash)

    def test_exact_receipt_replay_returns_same_frozen_selection(self):
        self.save()
        item = stream(self.source, self.c)
        original = self.select(item)
        replayed = replay_price_group_selection(
            self.db, receipt=original.receipt, receipt_sha256=original.receipt_sha256)
        self.assertEqual(replayed, original)

    def test_late_backdated_correction_changes_fresh_read_but_not_old_receipt_replay(self):
        self.save("original", TIME_A, {DAY_A: "10.50"})
        item = stream(self.source, self.c)
        recorded = self.select(item, cutoff=TIME_B)
        self.save("late-correction", TIME_B, {DAY_A: "12", DAY_B: "13"}, received=TIME_C)
        fresh = read_price_group_as_of(self.db, streams=(item,), cutoff=TIME_C)
        self.assertEqual(fresh[0].prices[0].request_id, "late-correction")
        with self.connect() as reopened:
            replayed = replay_price_group_selection(
                reopened, receipt=recorded.receipt, receipt_sha256=recorded.receipt_sha256)
        self.assertEqual(replayed.prices[0].prices[0].request_id, "original")

    def test_lexical_tie_winner_is_bound_even_after_smaller_identical_request_arrives(self):
        self.save("z-first", TIME_A, {DAY_A: "10.50"}, received=TIME_A)
        self.save("b-first", TIME_A, {DAY_A: "10.50"}, received=TIME_A)
        item = stream(self.source, self.c)
        recorded = self.select(item, cutoff=TIME_B)
        self.assertEqual(recorded.prices[0].prices[0].request_id, "b-first")
        old_row_hash = recorded.prices[0].prices[0].content_hash
        self.save("a-first", TIME_A, {DAY_A: "10.50"}, received=TIME_A)
        fresh = read_price_group_as_of(self.db, streams=(item,), cutoff=TIME_B)
        self.assertEqual(fresh[0].prices[0].request_id, "a-first")
        self.assertEqual(fresh[0].prices[0].content_hash, old_row_hash)
        with self.connect() as reopened:
            replayed = replay_price_group_selection(
                reopened, receipt=recorded.receipt, receipt_sha256=recorded.receipt_sha256)
        self.assertEqual(replayed.prices[0].prices[0].request_id, "b-first")
        self.assertEqual(replayed.prices[0].prices[0].content_hash, old_row_hash)

    def test_backdated_substitution_changes_fresh_read_but_exact_replay_keeps_original(self):
        self.save("original", TIME_A, {DAY_A: "10.50"})
        item = stream(self.source, self.c)
        recorded = self.select(item, cutoff=TIME_B)
        self.save("backdated-substitution", TIME_B, {DAY_A: "12", DAY_B: "13"}, received=TIME_B)
        self.assertEqual(read_price_group_as_of(
            self.db, streams=(item,), cutoff=TIME_B)[0].prices[0].request_id,
            "backdated-substitution")
        replayed = replay_price_group_selection(
            self.db, receipt=recorded.receipt, receipt_sha256=recorded.receipt_sha256)
        self.assertEqual(replayed.prices[0].prices[0].request_id, "original")

    def test_canonical_receipt_edit_with_recomputed_hash_is_detected(self):
        self.save()
        recorded = self.select(stream(self.source, self.c))
        document = json.loads(recorded.receipt)
        document["streams"][0]["prices"][0]["request_id"] = "edited-request"
        edited = (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
        self.reject("historical_selection_replay_mismatch", replay_price_group_selection,
                    self.db, receipt=edited, receipt_sha256=hashlib.sha256(edited).hexdigest())

    def test_recomputed_hash_cannot_hide_false_metadata_unordered_dates_or_duplicate_stream(self):
        self.save("two", TIME_B, {DAY_A: "10", DAY_B: "11"})
        recorded = self.select(stream(self.source, self.c, (DAY_A, DAY_B)))

        def false_currency(document):
            document["streams"][0]["metadata"]["currency"] = "EUR"

        def unordered_dates(document):
            item = document["streams"][0]
            item["sessions"].reverse()
            item["prices"].reverse()

        def duplicate_stream(document):
            document["streams"].append(json.loads(json.dumps(document["streams"][0])))

        for name, mutate in (("metadata", false_currency), ("dates", unordered_dates),
                             ("identity", duplicate_stream)):
            with self.subTest(name=name):
                document = json.loads(recorded.receipt)
                mutate(document)
                edited = (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
                self.reject("historical_selection_receipt_invalid", replay_price_group_selection,
                            object(), receipt=edited,
                            receipt_sha256=hashlib.sha256(edited).hexdigest())

    def test_missing_stream_or_proof_rejects_whole_group_without_partial_selection(self):
        other_source = "history-selection-other-" + uuid4().hex
        other = replace(self.c, symbol="OTHER", instrument_id="TESTX:OTHER")
        self.save()
        requested = (stream(self.source, self.c), stream(other_source, other))
        self.reject("historical_sessions_missing", self.select, *requested)
        self.save("legacy", source=other_source, c=other, legacy=True)
        self.reject("historical_provenance_required", self.select, *requested)

    def test_missing_archived_proof_rejects_whole_replay(self):
        saved = self.save()
        recorded = self.select(stream(self.source, self.c))
        with self.db.transaction(force_rollback=True):
            self.db.execute("ALTER TABLE labbet_api.request_provenance DISABLE TRIGGER USER")
            self.db.execute("DELETE FROM labbet_api.request_provenance WHERE run_id=%s", (saved.run_id,))
            self.reject("provenance_integrity", replay_price_group_selection,
                        self.db, receipt=recorded.receipt, receipt_sha256=recorded.receipt_sha256)

    def test_understated_run_header_still_fetches_one_extra_row_and_rejects_whole_replay(self):
        saved = self.save("two-rows", TIME_B, {DAY_A: "10", DAY_B: "11"})
        recorded = self.select(stream(self.source, self.c, (DAY_A, DAY_B)))
        with self.db.transaction(force_rollback=True):
            self.db.execute("ALTER TABLE labbet_api.ingestion_runs DISABLE TRIGGER USER")
            self.db.execute("UPDATE labbet_api.ingestion_runs SET row_count=1 WHERE run_id=%s",
                            (saved.run_id,))
            self.reject("provenance_integrity", replay_price_group_selection,
                        self.db, receipt=recorded.receipt, receipt_sha256=recorded.receipt_sha256)

    def test_existing_shared_archive_limits_bound_selection_and_replay_sql(self):
        other_source = "history-selection-other-" + uuid4().hex
        other = replace(self.c, symbol="OTHER", instrument_id="TESTX:OTHER")
        self.save()
        self.save("other", source=other_source, c=other)
        requested = (stream(self.source, self.c), stream(other_source, other))
        recorded = self.select(*requested)
        with patch.object(api_history, "MAX_HISTORY_RUNS", 1):
            self.reject("historical_read_limit", self.select, *requested)
            self.reject("historical_read_limit", replay_price_group_selection,
                        self.db, receipt=recorded.receipt, receipt_sha256=recorded.receipt_sha256)


if __name__ == "__main__":
    unittest.main(verbosity=2)
