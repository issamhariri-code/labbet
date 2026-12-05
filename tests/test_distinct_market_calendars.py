"""Provider-independent market/calendar separation using reviewed 2026 exchange days."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import unittest
from zoneinfo import ZoneInfo

from api_availability import (plan_daily_request, require_available, validate_daily_request,
                              validate_source_availability)
from api_contracts import ApiFailure, DailyContract, SessionAvailability, SourceAvailability
from api_history import HistoricalStream, read_price_group_as_of
from api_provenance import RequestProvenance
from api_storage import persist_batch, read_request_provenance
import test_api_history as history_fixture


# Reviewed 2026 calendars:
# https://www.nasdaqtrader.com/Trader.aspx?id=Calendar
# https://www.londonstockexchange.com/en/resources/markets-products/business-days
NASDAQ_DAYS = tuple(date(2026, 9, day) for day in (1, 2, 3, 4, 8))
NASDAQ_DAYS = (date(2026, 8, 28), date(2026, 8, 31), *NASDAQ_DAYS)
LONDON_DAYS = (date(2026, 8, 28), *(date(2026, 9, day) for day in (1, 2, 3, 4, 7, 8)))
REFERENCE = datetime(2026, 9, 9, 12, tzinfo=timezone.utc)


def contract(symbol, instrument, *, exchange, currency, timezone_name, days):
    zone = ZoneInfo(timezone_name)
    close_time = (16, 0) if exchange == "XNAS" else (16, 30)
    sessions = tuple((day, datetime(day.year, day.month, day.day, *close_time, tzinfo=zone))
                     for day in days)
    return DailyContract(symbol=symbol, instrument_id=instrument, currency=currency,
        exchange=exchange, timezone=timezone_name, price_basis="raw",
        calendar_version=f"{exchange.lower()}-official-2026-fixture-v1",
        calendar_valid_from=date(2026, 8, 28), calendar_valid_until=date(2026, 9, 9),
        sessions=sessions, minimum_sessions=len(sessions), max_rows=100,
        schema_version="distinct-market-calendar-fixture-v1")


NASDAQ = contract("DUAL", "XNAS:DUAL", exchange="XNAS", currency="USD",
                  timezone_name="America/New_York", days=NASDAQ_DAYS)
LONDON = contract("DUAL", "XLON:DUAL", exchange="XLON", currency="GBP",
                  timezone_name="Europe/London", days=LONDON_DAYS)
DOTTED = contract("VOD.L", "XLON:VOD.L", exchange="XLON", currency="GBP",
                  timezone_name="Europe/London", days=LONDON_DAYS)


def availability(source, c):
    # Synthetic provider publication rule: forty-five minutes after each exchange close.
    return SourceAvailability(source, "synthetic-close-plus-45m-v1", c.fingerprint,
        tuple(SessionAvailability(day, close + timedelta(minutes=45)) for day, close in c.sessions))


def metadata(c):
    return dict(currency=c.currency, market=c.exchange, market_timezone=c.timezone,
                price_basis=c.price_basis, schema_version=c.schema_version)


def capture(source, request_id, c, base):
    schedule = availability(source, c)
    request = plan_daily_request(c, REFERENCE)
    proof = RequestProvenance(c, schedule, request, "c" * 64)
    rows = tuple((c.symbol, day, Decimal(base), Decimal(base) + 2, Decimal(base) - 2,
                  Decimal(base) + Decimal(index).scaleb(-2), 1_000 + index)
                 for index, (day, _) in enumerate(c.sessions, start=1))
    return dict(source_id=source, instrument_id=c.instrument_id, symbol=c.symbol,
        request_id=request_id, observed_at=c.sessions[-1][1].astimezone(timezone.utc),
        received_at=REFERENCE, config_version=proof.config_version,
        payload_hash=sha256(repr(rows).encode()).hexdigest(), metadata=metadata(c),
        rows=rows, provenance=proof)


class DistinctCalendarContractTests(unittest.TestCase):
    def assertFailure(self, code, operation, *args, **kwargs):
        with self.assertRaises(ApiFailure) as caught:
            operation(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def test_official_holiday_difference_freezes_independent_requests_and_bounds(self):
        self.assertIn(date(2026, 8, 31), NASDAQ_DAYS)
        self.assertNotIn(date(2026, 8, 31), LONDON_DAYS)
        self.assertIn(date(2026, 9, 7), LONDON_DAYS)
        self.assertNotIn(date(2026, 9, 7), NASDAQ_DAYS)
        for source, c in (("synthetic-nasdaq", NASDAQ), ("synthetic-london", LONDON)):
            schedule = availability(source, c)
            self.assertEqual(validate_source_availability(schedule, source_id=source,
                rule_version=schedule.rule_version, contract=c), schedule)
            request = plan_daily_request(c, REFERENCE)
            self.assertEqual(request.sessions, tuple(day for day, _ in c.sessions))
            self.assertTrue(all(entry.not_before > close.astimezone(timezone.utc)
                                for entry, (_, close) in zip(schedule.entries, c.sessions)))
            self.assertFailure("data_not_available", require_available, schedule,
                (c.sessions[-1][0],), schedule.entries[-1].not_before - timedelta(microseconds=1))

        self.assertNotEqual(NASDAQ.fingerprint, LONDON.fingerprint)
        self.assertFailure("request_contract_mismatch", validate_daily_request,
            plan_daily_request(NASDAQ, REFERENCE), LONDON, REFERENCE)
        self.assertFailure("availability_contract_mismatch", validate_source_availability,
            availability("synthetic-nasdaq", NASDAQ), source_id="synthetic-nasdaq",
            rule_version="synthetic-close-plus-45m-v1", contract=LONDON)

        copied_dates = SourceAvailability("synthetic-london", "synthetic-close-plus-45m-v1",
            LONDON.fingerprint, tuple(SessionAvailability(day, close + timedelta(minutes=45))
                for day, close in NASDAQ.sessions))
        self.assertFailure("availability_coverage", validate_source_availability, copied_dates,
            source_id="synthetic-london", rule_version=copied_dates.rule_version, contract=LONDON)

    def test_dotted_symbol_is_valid_but_exchange_and_currency_remain_in_fingerprint(self):
        self.assertEqual(DOTTED.symbol, "VOD.L")
        self.assertNotEqual(DOTTED.fingerprint, LONDON.fingerprint)
        self.assertEqual((DOTTED.exchange, DOTTED.currency, DOTTED.timezone),
                         ("XLON", "GBP", "Europe/London"))


class DistinctCalendarPostgresTests(unittest.TestCase):
    setUpClass = history_fixture.HistoricalReadPostgresTests.__dict__["setUpClass"]
    connect = history_fixture.HistoricalReadPostgresTests.__dict__["connect"]

    def setUp(self):
        self.db = self.connect()
        self.addCleanup(self.db.close)

    def test_group_read_keeps_same_ticker_markets_and_dotted_symbol_separate(self):
        cases = (("synthetic-nasdaq", "nasdaq", NASDAQ, "10"),
                 ("synthetic-london", "london", LONDON, "20"),
                 ("synthetic-london-dot", "dotted", DOTTED, "30"))
        for source, request_id, c, base in cases:
            persist_batch(self.db, **capture(source, request_id, c, base))

        streams = tuple(HistoricalStream(source, c.instrument_id, metadata(c),
                        tuple(day for day, _ in c.sessions)) for source, _, c, _ in cases)
        grouped = read_price_group_as_of(self.db, streams=streams, cutoff=REFERENCE)
        self.assertEqual(tuple(result.cutoff for result in grouped), (REFERENCE,) * 3)
        self.assertEqual(tuple(price.symbol for result in grouped for price in result.prices[:1]),
                         ("DUAL", "DUAL", "VOD.L"))
        self.assertEqual(tuple(price.trade_date for price in grouped[0].prices), NASDAQ_DAYS)
        self.assertEqual(tuple(price.trade_date for price in grouped[1].prices), LONDON_DAYS)
        self.assertEqual(tuple(price.trade_date for price in grouped[2].prices), LONDON_DAYS)
        self.assertNotEqual(grouped[0].contract_hash, grouped[1].contract_hash)

        for (source, request_id, c, _), result in zip(cases, grouped, strict=True):
            proof = read_request_provenance(self.db, source_id=source, request_id=request_id)
            self.assertEqual((proof.contract.exchange, proof.contract.currency,
                              proof.contract.instrument_id, proof.contract.symbol),
                             (c.exchange, c.currency, c.instrument_id, c.symbol))
            self.assertTrue(all(price.provenance_hash == proof.fingerprint for price in result.prices))

        wrong_market = HistoricalStream("synthetic-london", LONDON.instrument_id,
                                        metadata(NASDAQ), LONDON_DAYS)
        with self.assertRaises(ApiFailure) as caught:
            read_price_group_as_of(self.db, streams=(wrong_market,), cutoff=REFERENCE)
        self.assertEqual(caught.exception.code, "historical_sessions_missing")
