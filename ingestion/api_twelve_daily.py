"""Twelve Data US equity EOD adapter. Publication, request and parse share one binding."""
from dataclasses import dataclass, field
from datetime import datetime, time
import re
from types import MappingProxyType
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from api_availability import plan_daily_request, validate_available_result
from api_contracts import ApiFailure, DailyContract, SessionAvailability, SourceAvailability, decode_json
from api_provenance import RequestProvenance, provenance_from_documents
from api_twelve_query import ADAPTER_ID, MARKET_ZONE, PATH, RULE, SCHEMA, TwelveListing, TwelveQuery
from api_validation import prepare_rows


_PRICES = (("open", "1. open"), ("high", "2. high"), ("low", "3. low"), ("close", "4. close"))
_PRICE = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,24})?", re.ASCII)
_VOLUME = re.compile(r"[0-9]{1,19}", re.ASCII)


def require_daily_success(data):
    if type(data) is not dict:
        raise ApiFailure("invalid_daily_response")
    if data.get("status") == "error":
        code = data.get("code")
        category = {400: "provider_request", 401: "authentication", 403: "permission",
                    404: "symbol_unavailable", 429: "rate_limited", 500: "provider_error"}
        raise ApiFailure(category.get(code, "provider_error") if type(code) is int else "provider_error",
                         status=429 if type(code) is int and code == 429 else None)
    if data.get("status") != "ok" or "code" in data or "message" in data:
        raise ApiFailure("invalid_daily_response")


def read_daily_values(data, contract, listing, sessions, *, adjustment):
    """Read OHLCV from a successful envelope without creating an ingestible batch."""
    if adjustment not in ("none", "splits"):
        raise ApiFailure("price_basis_mismatch")
    expected = dict(symbol=contract.symbol, interval="1day", currency=contract.currency,
                    exchange_timezone=contract.timezone, exchange="NASDAQ",
                    mic_code=listing.segment_mic, type="Common Stock")
    return _validated_daily_values(data, contract, sessions, adjustment, expected)


def read_reference_etf(data, contract, sessions):
    """Audit only. No account access, ingestion binding or authorization to persist."""
    require_daily_success(data)
    if (type(contract) is not DailyContract or contract.symbol not in ("SPY", "IWM")
            or contract.instrument_id != "ARCX:" + contract.symbol or contract.exchange != "ARCX"
            or contract.currency != "USD" or contract.timezone != MARKET_ZONE
            or contract.price_basis != "raw" or not sessions
            or sessions != tuple(day for day, _ in contract.sessions)
            or len(sessions) != contract.minimum_sessions or len(sessions) > min(5000, contract.max_rows)):
        raise ApiFailure("source_contract_mismatch")
    expected = dict(symbol=contract.symbol, interval="1day", currency="USD",
                    exchange_timezone=MARKET_ZONE, exchange="NYSE", mic_code="ARCX", type="ETF")
    return _validated_daily_values(data, contract, sessions, "none", expected)


def _validated_daily_values(data, contract, sessions, adjustment, expected):
    meta = data.get("meta")
    if type(meta) is not dict or any(meta.get(key) != value for key, value in expected.items()):
        raise ApiFailure("source_metadata_mismatch")
    # The published schema does not promise an echo. Contradictory evidence fails closed.
    basis_names = ("raw",) if adjustment == "none" else ("splits", "split_adjusted")
    for section in (data, meta):
        if (section.get("adjust", adjustment) != adjustment
                or section.get("price_basis", basis_names[0]) not in basis_names):
            raise ApiFailure("price_basis_mismatch")
    values = data.get("values")
    if type(values) is not list or len(values) != len(sessions):
        raise ApiFailure("incomplete_series")
    prices = {}
    for row, day in zip(values, reversed(sessions)):
        key = day.isoformat()
        if type(row) is not dict or row.get("datetime") != key:
            raise ApiFailure("request_sessions_mismatch")
        normalized = {}
        for wire, internal in _PRICES:
            value = row.get(wire)
            if type(value) is not str or _PRICE.fullmatch(value) is None:
                raise ApiFailure("invalid_price")
            normalized[internal] = value
        volume = row.get("volume")
        if type(volume) is not str or _VOLUME.fullmatch(volume) is None:
            raise ApiFailure("invalid_volume")
        normalized["5. volume"] = volume
        prices[key] = MappingProxyType(normalized)
    try:
        rows = prepare_rows(contract.symbol, prices, schema_version=contract.schema_version)
    except ValueError:
        raise ApiFailure("invalid_ohlcv") from None
    return MappingProxyType(prices), rows


def _publication_schedule(source_id, contract, calendar):
    # The supplied exchange calendar must extend to the next reviewed session.
    if (type(calendar) is not DailyContract or calendar.exchange != contract.exchange
            or calendar.timezone != contract.timezone
            or calendar.calendar_version != contract.calendar_version
            or calendar.calendar_valid_from > contract.calendar_valid_from
            or calendar.calendar_valid_until < contract.calendar_valid_until):
        raise ApiFailure("invalid_publication_calendar")
    overlap = tuple((day, close) for day, close in calendar.sessions
                    if contract.calendar_valid_from <= day <= contract.calendar_valid_until)
    if not overlap or overlap != contract.sessions:
        raise ApiFailure("invalid_publication_calendar")
    successors = {left[0]: right[0] for left, right in zip(calendar.sessions, calendar.sessions[1:])}
    if overlap[-1][0] not in successors:
        raise ApiFailure("missing_successor_session")
    first_instant_after_midnight = time(microsecond=1)
    zone = ZoneInfo(MARKET_ZONE)
    entries = tuple(SessionAvailability(day, datetime.combine(successors[day],
                    first_instant_after_midnight, tzinfo=zone)) for day, _ in overlap)
    return SourceAvailability(source_id, RULE, contract.fingerprint, entries)


@dataclass(frozen=True, slots=True, init=False)
class TwelveInstrument:
    adapter_id = ADAPTER_ID
    listing: TwelveListing
    availability: SourceAvailability

    def __init__(self, source_id, listing, contract, calendar):
        if type(contract) is not DailyContract or type(listing) is not TwelveListing:
            raise ApiFailure("source_contract_mismatch")
        listing.validate_contract(contract)
        object.__setattr__(self, "listing", listing)
        object.__setattr__(self, "availability", _publication_schedule(source_id, contract, calendar))

    @classmethod
    def from_config(cls, source_id, listing, contract, calendar):
        if type(listing) is not dict or set(listing) != {"instrument_id", "segment_mic"}:
            raise ApiFailure("invalid_listing")
        return cls(source_id, TwelveListing(**listing), contract, calendar)

    def bind(self, contract, request, profile_hash):
        query = TwelveQuery(self.listing, request.sessions[-1], len(request.sessions))
        proof = RequestProvenance(contract, self.availability, request, profile_hash, query)
        return TwelveDailyRequest.from_proof(proof)


class TwelveDailyAdapter:
    __slots__ = ()
    adapter_id = ADAPTER_ID
    binding_type = TwelveInstrument


@dataclass(frozen=True, slots=True)
class _Capture:
    query: TwelveQuery
    manifest: str = field(repr=False)
    record: str = field(repr=False)


@dataclass(frozen=True, slots=True, init=False)
class TwelveDailyRequest:
    _capture: _Capture

    def __init__(self, source_id, listing, contract, calendar, reference_time, profile_config_hash):
        instrument = TwelveInstrument(source_id, listing, contract, calendar)
        job = instrument.bind(contract, plan_daily_request(contract, reference_time), profile_config_hash)
        object.__setattr__(self, "_capture", job._capture)

    @classmethod
    def from_proof(cls, proof):
        if type(proof) is not RequestProvenance or type(proof.provider_query) is not TwelveQuery:
            raise ApiFailure("invalid_request_binding")
        job = object.__new__(cls)
        object.__setattr__(job, "_capture", _Capture(proof.provider_query, proof.manifest_document, proof.request_document))
        return job

    @property
    def listing(self):
        return self._capture.query.listing

    @property
    def target(self):
        return self._capture.query.target

    def authenticated_url(self, endpoint, secret):
        parts = urlsplit(endpoint)
        if parts.path != PATH or parts.query or parts.fragment:
            raise ApiFailure("adapter_endpoint_mismatch")
        return parts.scheme + "://" + parts.netloc + self.target + "&" + urlencode({"apikey": secret})

    @property
    def provenance(self):
        return provenance_from_documents(self._capture.manifest, self._capture.record)

    def parse(self, body, received_at):
        return self.parse_response(decode_json(body), received_at)

    def parse_response(self, data, received_at):
        require_daily_success(data)
        proof = self.provenance
        contract = proof.contract
        prices, _ = read_daily_values(data, contract, self.listing, proof.request.sessions, adjustment="none")
        observed = dict(contract.sessions)[proof.request.sessions[-1]]
        validate_available_result(proof.availability, proof.request, contract, prices, observed, received_at)
        return prices, observed
