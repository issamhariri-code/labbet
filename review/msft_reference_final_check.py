"""Exact, bounded MSFT cross-provider controls. No raw values in the result."""
from datetime import date, datetime, time
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from api_price_precision import PRECISE_SCHEMA
from api_twelve_daily import read_daily_values, require_daily_success
from api_twelve_query import TwelveListing


def canonical_day(value):
    if type(value) is not str:
        raise ValueError("invalid_control_date")
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("invalid_control_date")
    return day


def frozen_controls(calendar, manifest):
    if (calendar.get("version") != "ref01-msft-calendar-v1" or calendar.get("instrument") != "XNAS:MSFT"
            or manifest.get("instrument") != "XNAS:MSFT" or manifest.get("currency") != "USD"):
        raise ValueError("control_identity_changed")
    days = tuple(canonical_day(v) for v in calendar["sessions"])
    if (len(days) != 1507 or days != tuple(sorted(set(days)))
            or (days[0], days[252], days[253], days[-1]) !=
               (date(2020, 12, 10), date(2021, 12, 10), date(2021, 12, 13), date(2026, 12, 10))):
        raise ValueError("calendar_changed")
    events = tuple(canonical_day(e["ex_date"]) for e in manifest["cash_events"])
    if len(events) != 24 or events != tuple(sorted(set(events))):
        raise ValueError("event_selection_changed")
    selected = {days[0], days[-1]}
    for event in events:
        if event not in days or days.index(event) == 0:
            raise ValueError("event_outside_calendar")
        index = days.index(event)
        selected.update((days[index - 1], event))
    selected = tuple(sorted(selected))
    if len(selected) != 50:
        raise ValueError("control_count_changed")
    return days, selected, events


def validate_rows(sessions, rows):
    if (not sessions or any(type(d) is not date for d in sessions)
            or tuple(sorted(set(sessions))) != tuple(sessions) or len(rows) != len(sessions)):
        raise ValueError("incomplete_series")
    for day, row in zip(sessions, rows, strict=True):
        if len(row) != 6 or type(row[0]) is not date or row[0] != day:
            raise ValueError("session_mismatch")
        values = row[1:5]
        if any(type(v) is not Decimal or not v.is_finite() or v <= 0
               or v.adjusted() > 12 or v.as_tuple().exponent < -24 for v in values):
            raise ValueError("invalid_price")
        opening, high, low, closing = values
        if not low <= opening <= high or not low <= closing <= high:
            raise ValueError("invalid_ohlc")
        if type(row[5]) is not int or not 0 <= row[5] < 2**63:
            raise ValueError("invalid_volume")


def parse_twelve(document, sessions):
    require_daily_success(document)
    contract = SimpleNamespace(symbol="MSFT", currency="USD", timezone="America/New_York",
                               schema_version=PRECISE_SCHEMA)
    _, rows = read_daily_values(document, contract, TwelveListing("XNAS:MSFT", "XNGS"),
                                sessions, adjustment="none")
    result = tuple(tuple(row[1:]) for row in reversed(rows))
    validate_rows(sessions, result)
    return result


def read_sip_pages(fetch, sessions, max_pages=2):
    if type(max_pages) is not int or not 1 <= max_pages <= 2:
        raise ValueError("page_budget_changed")
    rows, seen, token = [], set(), None
    for _ in range(max_pages):
        page = fetch(token)
        if (type(page) is not dict or set(page) != {"bars", "next_page_token", "symbol"}
                or page["symbol"] != "MSFT" or type(page["bars"]) is not list
                or len(page["bars"]) > 1000):
            raise ValueError("invalid_sip_envelope")
        for bar in page["bars"]:
            if type(bar) is not dict or not {"t", "o", "h", "l", "c", "v"} <= bar.keys():
                raise ValueError("invalid_sip_bar")
            if type(bar["t"]) is not str:
                raise ValueError("invalid_session_stamp")
            stamp = datetime.fromisoformat(bar["t"].replace("Z", "+00:00"))
            if stamp.utcoffset() is None:
                raise ValueError("timezone_missing")
            local = stamp.astimezone(ZoneInfo("America/New_York"))
            if local.time() != time(0):
                raise ValueError("invalid_session_time")
            prices = tuple(bar[k] for k in ("o", "h", "l", "c"))
            if any(type(v) not in (int, Decimal) for v in prices):
                raise ValueError("invalid_price_type")
            rows.append((local.date(), *(Decimal(v) for v in prices), bar["v"]))
            if len(rows) > len(sessions):
                raise ValueError("extra_sip_rows")
        token = page["next_page_token"]
        if token is None:
            validate_rows(sessions, rows)
            return tuple(rows)
        if type(token) is not str or not token or len(token) > 1024 or token in seen:
            raise ValueError("invalid_page_token")
        seen.add(token)
    raise ValueError("page_limit_reached")


def compare_controls(sessions, selected, ex_dates, twelve, sip):
    validate_rows(sessions, twelve)
    validate_rows(sessions, sip)
    if (not selected or tuple(sorted(set(selected))) != tuple(selected)
            or not set(selected) <= set(sessions) or not set(ex_dates) <= set(selected)):
        raise ValueError("invalid_control_selection")
    names = ("open", "high", "low", "close", "volume")
    counts = {k: {"equal": 0, "different": 0} for k in names}
    indices = {day: i for i, day in enumerate(sessions)}
    findings, flags = [], []
    for day in selected:
        left, right = twelve[indices[day]], sip[indices[day]]
        for i, field in enumerate(names, 1):
            equal = left[i] == right[i]
            counts[field]["equal" if equal else "different"] += 1
            if not equal:
                findings.append(dict(date=day.isoformat(), field=field,
                    sip_relative_to_twelve="higher" if right[i] > left[i] else "lower",
                    ex_date=day in ex_dates))
        for source, row in (("twelve", left), ("sip", right)):
            if row[5] == 0 or row[2] == row[3]:
                flags.append(dict(date=day.isoformat(), source=source, zero_volume=row[5] == 0,
                                  zero_range=row[2] == row[3]))
    different = sum(counts[k]["different"] for k in names[:4])
    return dict(control_dates=len(selected), price_fields=4 * len(selected), fields=counts,
        equal_price_fields=4 * len(selected) - different, different_price_fields=different,
        differing_fields=findings, activity_flags=flags,
        price_assessment="differences_require_review" if different else "equal_on_control_dates",
        volume_assessment="differences_require_definition_review" if counts["volume"]["different"] else "equal_on_control_dates",
        upstream_independence="not_established", historical_visibility="not_established",
        full_history_price_certificate=False, reference_ready=False,
        final_decision="pending_human_REF01_review")
