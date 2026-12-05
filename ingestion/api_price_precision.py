"""Storage precision is part of a price stream's versioned data contract."""
from dataclasses import dataclass
from decimal import Decimal


PRECISE_SCHEMA = "us-equity-eod-raw-ohlcv-v2"


@dataclass(frozen=True, slots=True)
class PricePrecision:
    scale: int
    unit: Decimal
    maximum: Decimal


LEGACY = PricePrecision(6, Decimal("0.000001"), Decimal("999999999999.999999"))
EXTENDED = PricePrecision(11, Decimal("0.00000000001"), Decimal("999999999999.99999999999"))


def price_precision(schema_version):
    return EXTENDED if schema_version == PRECISE_SCHEMA else LEGACY
