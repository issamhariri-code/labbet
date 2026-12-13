"""Executable contract for the second source. Quotes and listing bindings are fixtures."""
from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import runpy
import unittest
from urllib.parse import parse_qs, urlsplit

from api_adapters import daily_adapter_spec
from api_contracts import ApiFailure, DailyContract
from api_twelve_daily import ADAPTER_ID, MARKET_ZONE, SCHEMA, TwelveDailyRequest, TwelveListing
from api_validation import prepare_rows


ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc
TICK = timedelta(microseconds=1)
REFERENCE = datetime(2026, 11, 20, 14, tzinfo=UTC)
CALENDAR = tuple((date.fromisoformat(day), datetime.fromisoformat(close))
                 for day, close in runpy.run_path(str(ROOT / "scripts/build_xnas_calendar_2026.py"))
                 ["build_sessions"]())
SEGMENTS = {"ONDS": "XNCM", "AAPL": "XNGS", "MSFT": "XNGS"}
QUOTES = {"ONDS": (10, 1729), "AAPL": (200, 9_007_199_254_740_993), "MSFT": (500, 31)}


def contract(symbol="ONDS", start=date(2026, 11, 16), end=date(2026, 11, 24), count=2):
    return DailyContract(symbol=symbol, instrument_id="XNAS:" + symbol, currency="USD",
                         exchange="XNAS", timezone=MARKET_ZONE, price_basis="raw",
                         calendar_version="xnas-2026-v1", calendar_valid_from=start,
                         calendar_valid_until=end, sessions=tuple((d, t) for d, t in CALENDAR
                         if start <= d <= end), minimum_sessions=count, max_rows=max(100, count),
                         schema_version=SCHEMA)


def calendar():
    return contract(start=date(2026, 1, 1), end=date(2026, 12, 31))


def plan(symbol="ONDS", reference=REFERENCE, source="fixture-twelve", profile_hash="b" * 64,
         **changes):
    c = changes.pop("contract", contract(symbol))
    arguments = dict(source_id=source, listing=TwelveListing(c.instrument_id, SEGMENTS[symbol]),
                     contract=c, calendar=calendar(), reference_time=reference,
                     profile_config_hash=profile_hash)
    return TwelveDailyRequest(**dict(arguments, **changes))


def payload(job):
    proof = job.provenance
    symbol = proof.contract.symbol
    price, volume = QUOTES[symbol]
    return dict(status="ok", meta=dict(symbol=symbol, interval="1day", currency="USD",
                exchange_timezone=MARKET_ZONE, exchange="NASDAQ", mic_code=SEGMENTS[symbol],
                type="Common Stock"), values=[
                    dict(datetime=day.isoformat(), open=str(price), high=str(price + 2),
                         low=str(price - 2), close=str(price + 1), volume=str(volume))
                    for day in reversed(proof.request.sessions)])


def wire(data):
    return json.dumps(data, separators=(",", ":")).encode()


class ContractTests(unittest.TestCase):
    def reject(self, code, operation, *args, **kwargs):
        with self.assertRaises(ApiFailure) as caught:
            operation(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn("private-provider-text", str(caught.exception))

    def test_reference_etf_audit_is_separate_from_equity_ingestion(self):
        from api_twelve_daily import read_reference_etf
        for ticker in ("SPY", "IWM"):
            job = plan()
            sessions = job.provenance.request.sessions
            schedule = tuple(item for item in job.provenance.contract.sessions if item[0] in sessions)
            c = replace(job.provenance.contract, symbol=ticker, instrument_id="ARCX:" + ticker,
                        exchange="ARCX", sessions=schedule)
            doc = payload(job)
            doc["meta"].update(symbol=ticker, exchange="NYSE", mic_code="ARCX", type="ETF")
            _, rows = read_reference_etf(doc, c, sessions)
            self.assertEqual([row[0] for row in rows], [ticker]*len(sessions))
            self.reject("invalid_listing", TwelveListing, c.instrument_id, "ARCX")
            for changed in (dict(symbol="QQQ"), dict(type="Common Stock"), dict(mic_code="XNYS"),
                            dict(exchange="NASDAQ"), dict(currency="CAD")):
                self.reject("source_metadata_mismatch", read_reference_etf,
                            dict(doc, meta=dict(doc["meta"], **changed)), c, sessions)
            self.reject("source_contract_mismatch", read_reference_etf, doc, c, sessions[:-1])
            self.reject("price_basis_mismatch", read_reference_etf, dict(doc, adjust="splits"), c, sessions)
            self.reject("incomplete_series", read_reference_etf, dict(doc, values=[]), c, sessions)

    def test_url_binds_exact_session_instrument_segment_adjustment_and_size(self):
        for symbol, segment in SEGMENTS.items():
            with self.subTest(symbol=symbol):
                url = urlsplit(plan(symbol).target)
                self.assertEqual((url.scheme, url.netloc, url.path), ("", "", "/time_series"))
                expected = dict(symbol=symbol, exchange="NASDAQ", mic_code=segment, type="Common Stock",
                                format="JSON", order="desc", interval="1day", outputsize="2",
                                end_date="2026-11-19T23:59:59", adjust="none")
                self.assertEqual(parse_qs(url.query), {k: [v] for k, v in expected.items()})

    def test_hundred_real_calendar_sessions_with_synthetic_values(self):
        job = plan(contract=contract(start=date(2026, 1, 1), count=100))
        prices, observed = job.parse(wire(payload(job)), REFERENCE)
        self.assertEqual(len(prepare_rows("ONDS", prices)), 100)
        self.assertEqual(observed, datetime(2026, 11, 19, 21, tzinfo=UTC))
        self.assertEqual(parse_qs(urlsplit(job.target).query)["outputsize"], ["100"])

    def test_registered_adapter_requires_reviewed_listing_raw_schema_and_publication_rule(self):
        spec = daily_adapter_spec(ADAPTER_ID)
        self.assertEqual(spec.production_endpoints, ("https://api.twelvedata.com/time_series",))
        self.assertEqual(spec.supported_contracts, frozenset({("raw", SCHEMA), ("raw","us-equity-eod-raw-ohlcv-v2")}))
        self.assertEqual(spec.availability_rules, frozenset({"twelve-us-eod-next-session-v1"}))
        self.assertIsNotNone(spec.binding_type)
        self.reject("unsupported_adapter", daily_adapter_spec, ADAPTER_ID + "-unknown")

    def test_listing_has_single_qualified_symbol_and_nasdaq_segment(self):
        for name, mic in (("XNAS:AAPL,MSFT", "XNGS"), ("XNAS:ondS", "XNCM"),
                          ("XNYS:ONDS", "XNCM"), ("XNAS:ONDS", "XNAS"), ("XNAS:ONDS", "???")):
            with self.subTest(listing=name, mic=mic):
                self.reject("invalid_listing", TwelveListing, name, mic)
        self.reject("source_contract_mismatch", plan, listing=TwelveListing("XNAS:AAPL", "XNGS"))

    def test_raw_us_equity_contract_required(self):
        for change in (dict(currency="EUR"), dict(exchange="XNYS"), dict(timezone="UTC"),
                       dict(schema_version="alphavantage-daily-v1"), dict(price_basis="adjusted"),
                       dict(minimum_sessions=5001, max_rows=5001), dict(symbol="MSFT")):
            with self.subTest(change=change):
                self.reject("source_contract_mismatch", plan, contract=replace(contract(), **change))

    def test_calendar_must_cover_exact_contract_dates_and_closes(self):
        c = contract()
        for change in (dict(calendar_version="other"), dict(exchange="XNYS"), dict(timezone="UTC"),
                       dict(calendar_valid_from=c.calendar_valid_from + timedelta(days=1),
                            sessions=c.sessions[1:]), dict(sessions=c.sessions[1:]),
                       dict(sessions=((c.sessions[0][0], c.sessions[0][1] + TICK),) + c.sessions[1:])):
            with self.subTest(fields=tuple(change)):
                self.reject("invalid_publication_calendar", plan, calendar=replace(c, **change))

    def test_unreviewed_year_boundary_has_no_publication_guess(self):
        self.reject("missing_successor_session", plan, calendar=contract())
        self.reject("missing_successor_session", plan, contract=calendar())

    def test_holidays_early_close_and_weekend_use_next_exchange_session(self):
        c = contract(start=date(2026, 11, 23), end=date(2026, 11, 30))
        job = plan(contract=c, reference=datetime(2026, 11, 30, 14, tzinfo=UTC))
        bounds = {x.session_date: x.not_before for x in job.provenance.availability.entries}
        self.assertNotIn(date(2026, 11, 26), bounds)
        self.assertEqual(dict(c.sessions)[date(2026, 11, 27)], datetime(2026, 11, 27, 18, tzinfo=UTC))
        self.assertEqual(bounds[date(2026, 11, 25)], datetime(2026, 11, 27, 5, tzinfo=UTC) + TICK)
        self.assertEqual(bounds[date(2026, 11, 27)], datetime(2026, 11, 30, 5, tzinfo=UTC) + TICK)

    def test_next_midnight_uses_dst_offset_on_successor_not_session_close(self):
        for friday, monday, hour in ((date(2026, 3, 6), date(2026, 3, 9), 4),
                                     (date(2026, 10, 30), date(2026, 11, 2), 5)):
            with self.subTest(day=friday):
                c = contract(start=friday, end=monday, count=1)
                boundary = datetime(monday.year, monday.month, monday.day, hour, tzinfo=UTC)
                self.reject("data_not_available", plan, reference=boundary, contract=c)
                job = plan(reference=boundary + TICK, contract=c)
                self.assertEqual(job.provenance.availability.entries[0].not_before, boundary + TICK)

    def test_newly_closed_unpublished_target_never_falls_back_to_yesterday(self):
        self.reject("data_not_available", plan, reference=datetime(2026, 11, 20, 21, tzinfo=UTC))
        self.reject("data_not_available", plan, reference=datetime(2026, 11, 21, 18, tzinfo=UTC))

    def test_request_and_normalized_prices_are_immutable(self):
        job = plan()
        with self.assertRaises(FrozenInstanceError):
            job.target = "changed"
        original = payload(job)
        prices, _ = job.parse(wire(original), REFERENCE)
        with self.assertRaises(TypeError):
            prices["2026-11-19"]["4. close"] = "1"
        original["values"][0]["close"] = "1"
        self.assertEqual(prices["2026-11-19"]["4. close"], "11")
        self.assertIsNot(job.provenance.contract, job.provenance.contract)

    def test_missing_or_conflicting_identity_fields_rejected(self):
        job = plan()
        for field, wrong in (("symbol", "AAPL"), ("mic_code", "XNGS"), ("mic_code", "XNAS"),
                             ("exchange", "NYSE"), ("type", "ETF"), ("currency", "EUR"),
                             ("exchange_timezone", "UTC"), ("interval", "1min")):
            for missing in (False, True):
                data = payload(job)
                if missing:
                    del data["meta"][field]
                else:
                    data["meta"][field] = wrong
                with self.subTest(field=field, missing=missing):
                    self.reject("source_metadata_mismatch", job.parse, wire(data), REFERENCE)

    def test_explicit_adjusted_metadata_refused(self):
        job = plan()
        for place in ("top", "meta"):
            for field, value in (("price_basis", "adjusted"), ("adjust", "splits")):
                data = payload(job)
                (data if place == "top" else data["meta"])[field] = value
                self.reject("price_basis_mismatch", job.parse, wire(data), REFERENCE)

    def test_error_responses_at_http_success_expose_only_bounded_category(self):
        job = plan()
        for code, category in ((400, "provider_request"), (401, "authentication"), (403, "permission"),
                               (404, "symbol_unavailable"), (429, "rate_limited"), (500, "provider_error"),
                               (503, "provider_error"), ("429", "provider_error"), ([], "provider_error")):
            self.reject(category, job.parse, wire(dict(status="error", code=code,
                        message="private-provider-text")), REFERENCE)

    def test_ambiguous_or_missing_success_status_is_rejected(self):
        job = plan()
        for change in (dict(status=None), dict(status="OK"), dict(code=429), dict(message="private-provider-text")):
            self.reject("invalid_daily_response", job.parse, wire(dict(payload(job), **change)), REFERENCE)

    def test_row_coverage_duplicates_order_and_time_labels(self):
        job = plan()
        a, b = payload(job)["values"]
        for rows, code in (([], "incomplete_series"), ([a], "incomplete_series"),
                           ([a, b, b], "incomplete_series"), ([a, a], "request_sessions_mismatch"),
                           ([b, a], "request_sessions_mismatch"), ([dict(a, datetime="2026-11-20"), b],
                            "request_sessions_mismatch"), ([dict(a, datetime="2026-11-19 00:00:00"), b],
                            "request_sessions_mismatch")):
            self.reject(code, job.parse, wire(dict(payload(job), values=rows)), REFERENCE)

    def test_exact_decimal_high_low_and_signed_bigint_limits(self):
        job = plan()
        for field, value, code in (("open", 10.1, "invalid_price"), ("low", "NaN", "invalid_price"),
                ("high", None, "invalid_price"), ("close", "1e1", "invalid_price"),
                ("close", "11.0000001", "invalid_ohlcv"), ("high", "8", "invalid_ohlcv"),
                ("low", "0", "invalid_ohlcv"), ("volume", True, "invalid_volume"),
                ("volume", "-1", "invalid_volume"), ("volume", "10.5", "invalid_volume"),
                ("volume", "9223372036854775808", "invalid_ohlcv")):
            with self.subTest(field=field, value=value):
                data = payload(job)
                data["values"][1][field] = value
                self.reject(code, job.parse, wire(data), REFERENCE)
        data = payload(job)
        data["values"][0].update(close="11.00000000", volume="9223372036854775807")
        self.assertEqual(prepare_rows("ONDS", job.parse(wire(data), REFERENCE)[0])[0][-1], 2**63 - 1)

    def test_json_wire_limits_and_duplicate_keys(self):
        job = plan()
        self.reject("response_size", job.parse, b" " * 1_048_577, REFERENCE)
        self.reject("invalid_encoding", job.parse, bytes([255]), REFERENCE)
        self.reject("duplicate_json_field", job.parse, b'{"status":"ok","status":"error"}', REFERENCE)
        self.reject("json_depth", job.parse, b"[" * 17 + b"]" * 17, REFERENCE)

    def test_receipt_rollback_and_stale_data_rejected(self):
        job = plan()
        self.reject("clock_rollback", job.parse, wire(payload(job)), REFERENCE - TICK)
        self.reject("stale_data", job.parse, wire(payload(job)), REFERENCE + timedelta(days=8))
