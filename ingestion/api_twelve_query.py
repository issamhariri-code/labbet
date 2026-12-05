"""Stable archive codecs for explicit, secret-free Twelve Data daily queries."""
from dataclasses import dataclass
from datetime import date
import re
from urllib.parse import urlencode

from api_contracts import ApiFailure
from api_price_precision import PRECISE_SCHEMA

ADAPTER_ID = "twelve-us-equity-eod-v1"
RULE = "twelve-us-eod-next-session-v1"
SCHEMA = "us-equity-eod-raw-ohlcv-v1"
MARKET_ZONE = "America/New_York"
PATH = "/time_series"


@dataclass(frozen=True, slots=True)
class TwelveListing:
    instrument_id: str
    segment_mic: str

    def __post_init__(self):
        if (type(self.instrument_id) is not str or re.fullmatch(r"XNAS:[A-Z]{1,5}", self.instrument_id) is None
                or type(self.segment_mic) is not str or self.segment_mic not in ("XNCM", "XNGS", "XNMS")):
            raise ApiFailure("invalid_listing")

    def validate_contract(self, contract):
        if (self.instrument_id != contract.instrument_id or self.instrument_id != "XNAS:" + contract.symbol
                or contract.exchange != "XNAS" or contract.timezone != MARKET_ZONE or contract.currency != "USD"
                or contract.schema_version not in (SCHEMA, PRECISE_SCHEMA)
                or contract.price_basis != "raw" or contract.minimum_sessions > 5000):
            raise ApiFailure("source_contract_mismatch")


@dataclass(frozen=True, slots=True)
class TwelveQuery:
    listing: TwelveListing
    end_date: date
    count: int
    version: int = 2

    def __post_init__(self):
        if (type(self.listing) is not TwelveListing or type(self.end_date) is not date
                or type(self.count) is not int or not 1 <= self.count <= 5000
                or type(self.version) is not int or self.version not in (1, 2)):
            raise ApiFailure("invalid_request_binding")

    def parameters(self):
        # V1 used a bare date. The account returned the preceding session for that upper bound.
        end = self.end_date.isoformat() + ("T23:59:59" if self.version == 2 else "")
        return dict(symbol=self.listing.instrument_id.split(":")[1], exchange="NASDAQ",
                    mic_code=self.listing.segment_mic, type="Common Stock", interval="1day", format="JSON",
                    order="desc", outputsize=str(self.count), end_date=end, adjust="none")

    @property
    def target(self):
        return PATH + "?" + urlencode(self.parameters())

    @property
    def config_identity(self):
        return [ADAPTER_ID, self.version, self.listing.instrument_id, self.listing.segment_mic]

    def to_json(self):
        return dict(version=self.version, adapter=ADAPTER_ID, instrument_id=self.listing.instrument_id,
                    path=PATH, parameters=self.parameters())

    def validate(self, contract, availability, request):
        self.listing.validate_contract(contract)
        if (availability.rule_version != RULE or self.count != len(request.sessions)
                or self.end_date != request.sessions[-1] or (contract.schema_version == PRECISE_SCHEMA and self.version < 2)):
            raise ApiFailure("invalid_request_binding")

    @classmethod
    def from_json(cls, raw, contract, request):
        if (type(raw) is not dict or type(raw.get("version")) is not int or raw["version"] not in (1, 2)
                or raw.get("adapter") != ADAPTER_ID or type(raw.get("parameters")) is not dict):
            raise ApiFailure("invalid_request_binding")
        listing = TwelveListing(contract.instrument_id, raw["parameters"].get("mic_code"))
        result = cls(listing, request.sessions[-1], len(request.sessions), raw["version"])
        if raw != result.to_json():
            raise ApiFailure("invalid_request_binding")
        return result
