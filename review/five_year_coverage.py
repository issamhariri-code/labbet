"""Date-only coverage assessment for reviewed Twelve Data responses."""
from datetime import date

from api_contracts import ApiFailure
from api_twelve_daily import require_daily_success

LISTINGS = {
    "ONDS": ("NASDAQ", "XNCM", "Common Stock"),
    "AEP": ("NASDAQ", "XNGS", "Common Stock"),
    "MTCH": ("NASDAQ", "XNGS", "Common Stock"),
    "OKTA": ("NASDAQ", "XNGS", "Common Stock"),
    "PTON": ("NASDAQ", "XNGS", "Common Stock"),
    "TEAM": ("NASDAQ", "XNGS", "Common Stock"),
    "SPY": ("NYSE", "ARCX", "ETF"),
    "IWM": ("NYSE", "ARCX", "ETF"),
}


def assess(document, symbol, sessions):
    """Report dates only; do not infer price accuracy or past availability."""
    require_daily_success(document)
    if symbol not in LISTINGS or not sessions or tuple(sorted(set(sessions))) != sessions:
        raise ApiFailure("invalid_coverage_plan")
    exchange, mic, kind = LISTINGS[symbol]
    metadata = document.get("meta")
    expected = dict(symbol=symbol, interval="1day", currency="USD",
                    exchange_timezone="America/New_York", exchange=exchange,
                    mic_code=mic, type=kind)
    if type(metadata) is not dict or any(metadata.get(k) != v for k, v in expected.items()):
        raise ApiFailure("source_metadata_mismatch")
    for section in (document, metadata):
        if section.get("adjust", "none") != "none" or section.get("price_basis", "raw") != "raw":
            raise ApiFailure("price_basis_mismatch")
    values = document.get("values")
    if type(values) is not list:
        raise ApiFailure("invalid_daily_response")
    returned = []
    for value in values:
        try:
            raw = value["datetime"]
            if type(raw) is not str:
                raise ValueError()
            day = date.fromisoformat(raw)
            if day.isoformat() != raw:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise ApiFailure("invalid_trade_date") from None
        returned.append(day)
    if len(returned) != len(set(returned)) or returned != sorted(returned, reverse=True):
        raise ApiFailure("duplicate_or_unordered_dates")
    outside = set(returned) - set(sessions)
    if outside:
        raise ApiFailure("out_of_range_dates")
    available = set(returned)
    missing = tuple(day for day in sessions if day not in available)
    return dict(symbol=symbol, required=len(sessions), present=len(sessions)-len(missing),
                missing=[day.isoformat() for day in missing], complete=not missing)
