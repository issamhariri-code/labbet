"""Network-free ONDS comparison. Inputs must be validated source observations."""
from datetime import date
from decimal import Decimal
from fractions import Fraction


def compare(sessions, twelve, sip):
    """Return counts only. Reject partial, duplicated, misordered or invalid rows.

    Each row is (date, open, high, low, close, volume). Price values must be
    Decimal and volume an integer; dates must match the locked sessions exactly.
    """
    if (not sessions or any(type(day) is not date for day in sessions)
            or tuple(sorted(set(sessions))) != tuple(sessions)):
        raise ValueError("invalid_calendar")
    if len(twelve) != len(sessions) or len(sip) != len(sessions):
        raise ValueError("incomplete_series")
    names = ("open", "high", "low", "close", "volume")
    result = {name: {"equal": 0, "different": 0} for name in names}
    over_cent = 0
    volume_within_one_percent = 0
    for day, left, right in zip(sessions, twelve, sip, strict=True):
        for row in (left, right):
            if len(row) != 6 or type(row[0]) is not date or row[0] != day:
                raise ValueError("session_mismatch")
            prices = row[1:5]
            if any(type(p) is not Decimal or not p.is_finite() or p <= 0
                   or p.adjusted() > 12 or p.as_tuple().exponent < -24 for p in prices):
                raise ValueError("invalid_price")
            opening, high, low, closing = prices
            if not (low <= opening <= high and low <= closing <= high):
                raise ValueError("invalid_ohlc")
            if type(row[5]) is not int or not 0 < row[5] < 2**63:
                raise ValueError("invalid_volume")
        for index, name in enumerate(names, 1):
            a, b = left[index], right[index]
            result[name]["equal" if a == b else "different"] += 1
            if index < 5 and abs(Fraction(a) - Fraction(b)) > Fraction(1, 100):
                over_cent += 1
        if abs(left[5] - right[5]) * 100 <= right[5]:
            volume_within_one_percent += 1
    return {"sessions": len(sessions), "fields": result,
            "price_fields_over_one_cent": over_cent,
            "volume_within_one_percent_of_sip": volume_within_one_percent}
