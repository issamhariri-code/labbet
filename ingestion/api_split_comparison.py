"""Exact, same-session comparisons for a single documented corporate action."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction

from api_contracts import ApiFailure


FIELDS = ("open", "high", "low", "close")


@dataclass(frozen=True, slots=True)
class SplitEvent:
    first_adjusted_session: date
    new_shares: int
    old_shares: int

    def __post_init__(self):
        if (type(self.first_adjusted_session) is not date
                or any(type(n) is not int or n <= 0 for n in (self.new_shares, self.old_shares))
                or self.new_shares == self.old_shares):
            raise ApiFailure("invalid_split_event")


def compare_split(event, sessions, raw, split_adjusted):
    """Inputs map each expected date to positive Decimal prices in OHLC order."""
    if (type(event) is not SplitEvent or type(sessions) is not tuple or not sessions
            or any(type(day) is not date for day in sessions)
            or tuple(sorted(set(sessions))) != sessions
            or event.first_adjusted_session not in sessions
            or not sessions[0] < event.first_adjusted_session < sessions[-1]
            or set(raw) != set(sessions) or set(split_adjusted) != set(sessions)):
        raise ApiFailure("split_sessions_mismatch")

    before_total = after_total = before_matched = after_matched = 0
    differences = []
    for day in sessions:
        pre_split = day < event.first_adjusted_session
        left, right = raw[day], split_adjusted[day]
        if (any(type(row) is not tuple or len(row) != len(FIELDS) for row in (left, right))
                or any(type(v) is not Decimal or not v.is_finite() or v <= 0 for v in left + right)):
            raise ApiFailure("invalid_split_prices")
        for field, original, adjusted in zip(FIELDS, left, right, strict=True):
            if pre_split:
                # Fractions preserve finite decimals even under a low ambient Decimal precision.
                matches = Fraction(original) * event.old_shares == Fraction(adjusted) * event.new_shares
                before_total += 1
                before_matched += matches
            else:
                matches = original == adjusted
                after_total += 1
                after_matched += matches
            if not matches:
                differences.append({"date": day.isoformat(), "field": field})
    return dict(status="mismatch" if differences else "verified", sessions=len(sessions),
                before_total=before_total, before_matched=before_matched,
                from_ex_total=after_total, from_ex_matched=after_matched, differences=differences)
