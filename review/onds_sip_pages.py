"""Offline pagination validation; transport and entitlement are external."""
from datetime import datetime, time
import json
from decimal import Decimal
from zoneinfo import ZoneInfo


def decode_page(body, max_bytes=2_000_000):
    """Decode bounded JSON without rounding prices or accepting duplicate keys."""
    if type(body) is not bytes or len(body) > max_bytes:
        raise ValueError("response_size")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate_json_key")
            result[key] = value
        return result

    def reject_constant(_):
        raise ValueError("nonfinite_json")

    try:
        return json.loads(body.decode("utf-8"), parse_float=Decimal,
                          object_pairs_hook=unique, parse_constant=reject_constant)
    except (UnicodeError, RecursionError, json.JSONDecodeError):
        raise ValueError("invalid_json") from None


def read_pages(fetch, sessions, max_pages):
    """Fetch bounded pages through injected callable; return validated daily rows."""
    if type(max_pages) is not int or not 1 <= max_pages <= 10:
        raise ValueError("page_limit")
    token = None
    seen = set()
    rows = []
    for _ in range(max_pages):
        doc = fetch(token)
        if (type(doc) is not dict or set(doc) != {"bars", "next_page_token", "symbol"}
                or doc["symbol"] != "ONDS"):
            raise ValueError("invalid_envelope")
        if type(doc["bars"]) is not list:
            raise ValueError("invalid_bars")
        for bar in doc["bars"]:
            if type(bar) is not dict or not {"t", "o", "h", "l", "c", "v"} <= bar.keys():
                raise ValueError("invalid_bar")
            stamp = datetime.fromisoformat(bar["t"].replace("Z", "+00:00"))
            if stamp.utcoffset() is None:
                raise ValueError("timezone_missing")
            local = stamp.astimezone(ZoneInfo("America/New_York"))
            if local.time() != time(0):
                raise ValueError("invalid_session_time")
            values = tuple(bar[k] for k in ("o", "h", "l", "c"))
            if any(type(value) not in (int, Decimal) for value in values):
                raise ValueError("invalid_price_type")
            rows.append((local.date(), *(Decimal(value) for value in values), bar["v"]))
        token = doc["next_page_token"]
        if token is None:
            if tuple(row[0] for row in rows) != tuple(sessions):
                raise ValueError("incomplete_or_unordered_sessions")
            return rows
        if type(token) is not str or not token or len(token) > 1024 or token in seen:
            raise ValueError("invalid_page_token")
        seen.add(token)
    raise ValueError("page_limit_reached")
