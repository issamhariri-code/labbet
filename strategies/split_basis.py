"""Point-in-time split adjustment for the offline signal and valuation tracks."""
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from fractions import Fraction

from api_split_comparison import SplitEvent
from api_storage import _digest, _metadata


def _utc(instant: datetime) -> datetime:
    if not isinstance(instant, datetime) or instant.utcoffset() is None:
        raise ValueError("A timezone-aware instant is required")
    return instant.astimezone(timezone.utc)


@dataclass(frozen=True)
class Quote:
    instrument: str
    session: date
    minor: int
    visible_at: datetime
    basis: str
    reference: str

    def __post_init__(self):
        if (not self.instrument or type(self.session) is not date or type(self.minor) is not int
                or self.minor <= 0 or self.basis not in {"raw", "split_adjusted"} or not self.reference):
            raise ValueError("Invalid price reference")
        object.__setattr__(self, "visible_at", _utc(self.visible_at))


@dataclass(frozen=True)
class SplitEvidence:
    instrument: str
    event: SplitEvent
    visible_at: datetime
    reference: str

    def __post_init__(self):
        if not self.instrument or not self.reference or not isinstance(self.event, SplitEvent):
            raise ValueError("A documented split is required")
        object.__setattr__(self, "visible_at", _utc(self.visible_at))


@dataclass(frozen=True)
class SignalSeries:
    instrument: str
    price_basis: str
    values: tuple[tuple[date, Fraction], ...]
    quote_refs: tuple[str, ...]
    split_ref: str | None


def signal_series(quotes: tuple[Quote, ...], action: SplitEvidence, *, through: date,
                  decision_at: datetime) -> SignalSeries:
    instant = _utc(decision_at)
    if type(quotes) is not tuple or not quotes or type(through) is not date:
        raise ValueError("A finite ordered series is required")
    days = tuple(quote.session for quote in quotes)
    if tuple(sorted(set(days))) != days:
        raise ValueError("Signal sessions must be ordered and unique")
    if any(quote.instrument != action.instrument or quote.visible_at > instant
           or quote.session > through for quote in quotes):
        raise ValueError("The quote is outside the visible instrument series")
    if any(quote.basis != "raw" for quote in quotes):
        raise ValueError("Split adjustment requires raw quotes")
    split = action.event
    effective = through >= split.first_adjusted_session
    if effective and action.visible_at > instant:
        raise ValueError("The effective split is not yet documented at the decision")
    ratio = Fraction(split.old_shares, split.new_shares)
    values = tuple((quote.session, Fraction(quote.minor) * ratio
                    if effective and quote.session < split.first_adjusted_session
                    else Fraction(quote.minor)) for quote in quotes)
    return SignalSeries(action.instrument, "split_adjusted" if effective else "raw", values,
                        tuple(quote.reference for quote in quotes), action.reference if effective else None)


@dataclass(frozen=True)
class CashDistribution:
    """Gross USD per share on the ex-date. Settlement is a separate event."""
    ex_date: date
    amount: Decimal
    reference: str

    def __post_init__(self):
        if (type(self.ex_date) is not date or type(self.amount) is not Decimal
                or not self.amount.is_finite() or self.amount <= 0 or not self.reference):
            raise ValueError("invalid_distribution")


@dataclass(frozen=True)
class ActionBook:
    """A complete, dated snapshot. A correction creates a new snapshot."""
    instrument: str
    source: str
    reference: str
    start: date
    through: date
    visible_at: datetime
    splits: tuple[SplitEvidence, ...]
    distributions: tuple[CashDistribution, ...]
    unresolved: tuple[date, ...] = ()

    def __post_init__(self):
        stamp = _utc(self.visible_at)
        if (not self.instrument or not self.source or not self.reference
                or type(self.start) is not date or type(self.through) is not date or self.start > self.through
                or any(type(items) is not tuple for items in (self.splits,self.distributions,self.unresolved))):
            raise ValueError("invalid_action_book")
        if any(s.instrument != self.instrument or s.visible_at > stamp for s in self.splits):
            raise ValueError("unverified_split")
        days = [s.event.first_adjusted_session for s in self.splits]
        refs = [s.reference for s in self.splits] + [d.reference for d in self.distributions]
        if len(set(days)) != len(days) or len(set(refs)) != len(refs):
            raise ValueError("duplicate_action")
        if any(not self.start <= day <= self.through
               for day in (*days, *(d.ex_date for d in self.distributions), *self.unresolved)):
            raise ValueError("action_outside_coverage")
        object.__setattr__(self, "visible_at", stamp)


@dataclass(frozen=True)
class AdjustedDay:
    session: date
    ohlc: tuple[Fraction, ...]
    volume: Fraction
    distribution: Fraction
    price_factor: Fraction
    raw_hash: str


def adjustment_window(group, books, *, stream, decision_at, action_source):
    """Use a single visible action vintage for the complete, validated raw window."""
    cutoff = _utc(decision_at)
    sessions = stream.sessions
    metadata = _metadata(stream.metadata)
    if (metadata["price_basis"] != "raw" or metadata["currency"] != "USD"
            or stream.source_id != group.source_id or stream.instrument_id != group.instrument_id
            or _digest(metadata) != group.contract_hash):
        raise ValueError("unverified_raw_contract")
    if (not sessions or tuple(sorted(set(sessions))) != sessions or _utc(group.cutoff) > cutoff
            or tuple(row.trade_date for row in group.prices) != sessions):
        raise ValueError("unbound_price_window")
    versions = {}
    for book in books:
        if book.visible_at > cutoff:
            continue
        if book.source != action_source or book.instrument != group.instrument_id:
            raise ValueError("wrong_action_identity")
        if versions.setdefault(book.visible_at, book) != book:
            raise ValueError("ambiguous_action_revision")
    if not versions:
        raise ValueError("missing_action_evidence")
    book = versions[max(versions)]
    first, last = sessions[0], sessions[-1]
    if last > cutoff.date() or book.start > first or book.through < last or any(
            first <= day <= last for day in book.unresolved):
        raise ValueError("incomplete_action_coverage")
    splits = {item.event.first_adjusted_session: item.event for item in book.splits}
    cash = {}
    for payment in book.distributions:
        cash[payment.ex_date] = cash.get(payment.ex_date, Fraction()) + Fraction(payment.amount)
    if any(first <= day <= last and day not in sessions for day in splits.keys() | cash.keys()):
        raise ValueError("action_off_calendar")
    if any(first <= day <= last for day in splits.keys() & cash.keys()):
        raise ValueError("same_day_share_basis_unknown")

    factor = Fraction(1)
    adjusted = []
    for row in reversed(group.prices):
        if not _utc(row.observed_at) <= _utc(row.received_at) <= _utc(group.cutoff):
            raise ValueError("unavailable_price_revision")
        prices = (row.open_price, row.high_price, row.low_price, row.close_price)
        if (any(type(value) is not Decimal or not value.is_finite() or value <= 0 for value in prices)
                or not row.low_price <= row.open_price <= row.high_price
                or not row.low_price <= row.close_price <= row.high_price
                or type(row.volume) is not int or row.volume < 0 or not row.content_hash):
            raise ValueError("invalid_raw_bar")
        day = row.trade_date
        adjusted.append(AdjustedDay(day, tuple(Fraction(v) * factor for v in prices),
                                    Fraction(row.volume) / factor, cash.get(day, 0) * factor,
                                    factor, row.content_hash))
        if day in splits:
            event = splits[day]
            factor *= Fraction(event.old_shares, event.new_shares)
    return book.reference, tuple(reversed(adjusted))


@dataclass(frozen=True)
class ValuedPosition:
    opened_session: date
    shares: int
    mark: Quote
    applied_splits: tuple[tuple[date, str], ...] = ()

    def __post_init__(self):
        if (type(self.opened_session) is not date or type(self.shares) is not int or self.shares <= 0
                or self.mark.basis != "raw" or self.opened_session > self.mark.session):
            raise ValueError("Position valuation requires actual shares and a raw mark")

    @property
    def value_minor(self) -> int:
        return self.shares * self.mark.minor


def apply_position_split(position: ValuedPosition, action: SplitEvidence, new_mark: Quote, *,
                         decision_at: datetime) -> ValuedPosition:
    instant = _utc(decision_at)
    event = action.event
    day = event.first_adjusted_session
    if any(applied_day == day for applied_day, _ in position.applied_splits):
        raise ValueError("Split already applied to the position")
    if (position.mark.instrument != action.instrument or new_mark.instrument != action.instrument
            or not position.mark.session < day <= new_mark.session or new_mark.basis != "raw"
            or max(action.visible_at, position.mark.visible_at, new_mark.visible_at) > instant):
        raise ValueError("Position split requires visible raw marks on each side of the event")
    shares = Fraction(position.shares * event.new_shares, event.old_shares)
    if shares.denominator != 1:
        raise ValueError("Fractional entitlement requires separate settlement evidence")
    return replace(position, shares=shares.numerator, mark=new_mark,
                   applied_splits=position.applied_splits + ((day, action.reference),))
