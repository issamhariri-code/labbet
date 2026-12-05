"""Opt-in source precision, actual PostgreSQL migration, replay, hashes and history."""
from dataclasses import replace
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import unittest
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from api_contracts import ApiFailure
from api_price_precision import PRECISE_SCHEMA
from api_storage import persist_batch, read_request_provenance
from api_validation import prepare_rows
from test_twelve_daily_contract import REFERENCE, SCHEMA, contract, payload, plan, wire
import test_twelve_multisymbol as multi


ROOT = Path(__file__).resolve().parents[1]


def fixture(source, price, *, schema=PRECISE_SCHEMA):
    specification = replace(contract("ONDS"), schema_version=schema)
    job = plan("ONDS", source=source, contract=specification)
    data = payload(job)
    for row in data["values"]:
        row["close"] = price
    return job, wire(data)


def write(db, job, body, request_id):
    prices, observed = job.parse(body, REFERENCE)
    proof = job.provenance
    rows = prepare_rows(proof.contract.symbol, prices, schema_version=proof.contract.schema_version)
    return persist_batch(
        db, source_id=proof.availability.source_id, instrument_id=proof.contract.instrument_id,
        symbol=proof.contract.symbol, request_id=request_id, observed_at=observed, received_at=REFERENCE,
        config_version=proof.config_version, payload_hash=sha256(body).hexdigest(),
        metadata=multi.metadata(proof.contract), rows=rows, provenance=proof,
    )


class ExactPriceTests(unittest.TestCase):
    def test_seven_and_eleven_nonzero_places_are_accepted_only_by_explicit_new_schema(self):
        for value in ("10.1234567", "10.12345678901", "10.1234567890100000"):
            for schema in (SCHEMA, PRECISE_SCHEMA):
                with self.subTest(value=value, schema=schema):
                    job, body = fixture("fixture", value, schema=schema)
                    if schema == SCHEMA:
                        with self.assertRaises(ApiFailure) as failure:
                            job.parse(body, REFERENCE)
                        self.assertEqual(failure.exception.code, "invalid_ohlcv")
                    else:
                        prices, _ = job.parse(body, REFERENCE)
                        rows = prepare_rows("ONDS", prices, schema_version=schema)
                        self.assertEqual(rows[0][5], Decimal(value))

    def test_twelfth_decimal_is_rejected_without_rounding_and_zero_volume_is_valid(self):
        job, body = fixture("fixture", "10.123456789011")
        with self.assertRaises(ApiFailure) as failure:
            job.parse(body, REFERENCE)
        self.assertEqual(failure.exception.code, "invalid_ohlcv")
        sample = payload(job)
        sample["values"][0]["volume"] = "0"
        prices, _ = job.parse(wire(sample), REFERENCE)
        self.assertEqual(prepare_rows("ONDS", prices, schema_version=PRECISE_SCHEMA)[0][-1], 0)

    def test_classic_and_new_range_boundaries_remain_distinct(self):
        cases = (("999999999999.999999", True, True),
                 ("999999999999.99999999999", False, True),
                 ("1000000000000", False, False))
        for value, legacy_ok, precise_ok in cases:
            row = {key: value for key in ("1. open", "2. high", "3. low", "4. close")}
            row["5. volume"] = "9007199254740993"
            for schema, accepted in ((SCHEMA, legacy_ok), ("unknown-old-format", legacy_ok),
                                     (PRECISE_SCHEMA, precise_ok)):
                with self.subTest(schema=schema, value=value):
                    if accepted:
                        rows = prepare_rows("ONDS", {"2026-11-19": row}, schema_version=schema)
                        self.assertEqual(rows[0][5], Decimal(value))
                    else:
                        with self.assertRaises(ValueError):
                            prepare_rows("ONDS", {"2026-11-19": row}, schema_version=schema)


class PrecisionPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        multi.FetchedSeriesTests.setUpClass.__func__(cls)

    def test_all_500_values_survive_reopening_a_hundred_session_onds_archive(self):
        source = "precision-100-" + uuid4().hex
        history = contract("ONDS", start=date(2026, 1, 1), count=100)
        history = replace(history, schema_version=PRECISE_SCHEMA)
        job = plan("ONDS", source=source, contract=history)
        data = payload(job)
        expected = {}
        for index, row in enumerate(data["values"], start=1):
            # Make every day distinguishable and exercise both 7 and 11 meaningful decimals.
            fraction = Decimal(index * 10 + 1).scaleb(-7 if index % 2 else -11)
            prices = tuple(Decimal(base) + fraction for base in (10, 12, 8, 11))
            volume = 9_007_199_254_740_993 + index
            for field, value in zip(("open", "high", "low", "close"), prices, strict=True):
                row[field] = str(value)
            row["volume"] = str(volume)
            expected[date.fromisoformat(row["datetime"])] = (*prices, volume)

        self.assertEqual((min(expected), max(expected), len(expected)),
                         (date(2026, 7, 1), date(2026, 11, 19), 100))
        with psycopg.connect(self.dsn, autocommit=True) as db:
            result = write(db, job, wire(data), "hundred-days")
            self.assertEqual(result.row_count, 100)
        with psycopg.connect(self.dsn, autocommit=True) as reopened:
            proof = read_request_provenance(reopened, source_id=source, request_id="hundred-days")
            restored = multi.read_prices_as_of(reopened, source_id=source, instrument_id=history.instrument_id,
                metadata=multi.metadata(history), sessions=proof.request.sessions, cutoff=REFERENCE)
        actual = {row.trade_date: (row.open_price, row.high_price, row.low_price, row.close_price, row.volume)
                  for row in restored.prices}
        self.assertEqual(actual, expected)

    def test_migrated_archive_roundtrip_replay_and_same_day_history_preserves_all_digits(self):
        source = "p11-" + uuid4().hex
        job, body = fixture(source, "10.12345678901")
        old_job, old_body = fixture(source, "10.123456", schema=SCHEMA)
        with psycopg.connect(self.dsn, autocommit=True) as db:
            first = write(db, job, body, "precise")
            again = write(db, job, body, "precise")
            self.assertTrue(again.replayed)
            self.assertEqual(first.run_id, again.run_id)
            write(db, old_job, old_body, "old")
        versions = ((job, "precise", "10.12345678901"), (old_job, "old", "10.123456"))
        with psycopg.connect(self.dsn, autocommit=True) as reopened:
            for request, request_id, expected in versions:
                proof = read_request_provenance(reopened, source_id=source, request_id=request_id)
                self.assertEqual(proof, request.provenance)
                result = multi.read_prices_as_of(
                    reopened, source_id=source, instrument_id=proof.contract.instrument_id,
                    metadata=multi.metadata(proof.contract), sessions=proof.request.sessions, cutoff=REFERENCE,
                )
                self.assertEqual([str(row.close_price) for row in result.prices], [expected, expected])

    def test_direct_sql_cannot_round_a_twelfth_or_a_seventh_legacy_decimal(self):
        source = "p11-" + uuid4().hex
        with psycopg.connect(self.dsn, autocommit=True) as db:
            for schema, value in ((SCHEMA, "10.1234567"), (PRECISE_SCHEMA, "10.123456789011")):
                job, body = fixture(source, "10.125", schema=schema)
                run_id = write(db, job, body, schema).run_id
                with self.assertRaises(psycopg.errors.CheckViolation):
                    db.execute("""
                        INSERT INTO labbet_api.price_revisions
                        SELECT gen_random_uuid(), run_id, source_id, instrument_id, contract_hash,
                               DATE '2026-01-02', observed_at, open_price, high_price, low_price, %s,
                               volume, content_hash
                          FROM labbet_api.price_revisions WHERE run_id = %s LIMIT 1
                    """, (Decimal(value), run_id))
                count = db.execute("SELECT count(*) FROM labbet_api.price_revisions WHERE run_id = %s",
                                   (run_id,)).fetchone()[0]
                self.assertEqual(count, 2)

    def test_missing_migration_fails_closed_then_upgrade_preserves_old_rows_hashes_and_scale(self):
        # setUpClass verifies the marked private test socket before any new database is created.
        name = "labbet_precision_test_" + uuid4().hex
        with psycopg.connect(self.dsn, autocommit=True) as root:
            root.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))

        with psycopg.connect(make_conninfo(self.dsn, dbname=name), autocommit=True) as db:
            for script in ("002_api_provenance.sql", "004_request_provenance.sql"):
                db.execute((ROOT / "sql" / script).read_text(encoding="utf8"))
            old_job, old_body = fixture("old-stream", "10.125", schema=SCHEMA)
            new_job, new_body = fixture("precise-stream", "10.1234567")
            original_id = write(db, old_job, old_body, "before").run_id

            def original_rows():
                return db.execute("""
                    SELECT close_price::text, content_hash, batch_hash, provenance_hash
                      FROM labbet_api.price_revisions
                      JOIN labbet_api.ingestion_runs USING (run_id)
                      JOIN labbet_api.request_provenance USING (run_id)
                     WHERE run_id = %s ORDER BY trade_date
                """, (original_id,)).fetchall()

            before = original_rows()
            with self.assertRaises(ApiFailure) as failure:
                write(db, new_job, new_body, "new")
            self.assertEqual(failure.exception.code, "storage_precision_schema_required")
            self.assertEqual(db.execute("SELECT count(*) FROM labbet_api.ingestion_runs").fetchone(), (1,))
            migration = (ROOT / "sql/005_exact_price_precision.sql").read_text(encoding="utf8")
            db.execute(migration)
            db.execute(migration)
            self.assertEqual(before, original_rows())
            self.assertEqual(before[0][0], "10.125000")
            self.assertTrue(write(db, old_job, old_body, "before").replayed)
            precise_id = write(db, new_job, new_body, "new").run_id
            stored = db.execute("SELECT DISTINCT close_price::text FROM labbet_api.price_revisions WHERE run_id = %s",
                                (precise_id,)).fetchone()
            self.assertEqual(stored, ("10.12345670000",))


class PrecisionRoleTests(unittest.TestCase):
    def test_ingestion_role_can_store_and_audit_precise_prices_with_history_immutable(self):
        from test_ingestion_role import connect

        source = "role-precise-" + uuid4().hex
        job, body = fixture(source, "10.12345678901")
        with connect() as db:
            self.assertEqual(db.execute("SELECT current_user").fetchone(), ("labbet_ingestion",))
            result = write(db, job, body, "exact")
            self.assertEqual(read_request_provenance(db, source_id=source, request_id="exact"), job.provenance)
            stored = db.execute("SELECT DISTINCT close_price::text FROM labbet_api.price_revisions WHERE run_id = %s",
                                (result.run_id,)).fetchone()
            self.assertEqual(stored, ("10.12345678901",))
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                db.execute("UPDATE labbet_api.price_revisions SET close_price = 0 WHERE run_id = %s", (result.run_id,))
