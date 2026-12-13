"""Versioned auction windows and holding periods for offline execution."""
from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import Enum


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("An explicit timezone is required")
    utc = value.astimezone(timezone.utc)
    if utc.astimezone(value.tzinfo).replace(tzinfo=None) != value.replace(tzinfo=None):
        raise ValueError("Nonexistent local time")
    return utc


class OrderType(Enum):
    MARKET_ON_OPEN = "market-on-open"
    MARKET_ON_CLOSE = "market-on-close"


class HoldingClass(Enum):
    SHORT = (1, 3)
    MEDIUM = (4, 10)
    LONG = (11, 30)


@dataclass(frozen=True)
class Auction:
    submission_opens: datetime
    submission_cutoff: datetime
    scheduled_fill: datetime

    def __post_init__(self):
        for field in ("submission_opens", "submission_cutoff", "scheduled_fill"):
            object.__setattr__(self, field, _utc(getattr(self, field)))
        if not self.submission_opens < self.submission_cutoff <= self.scheduled_fill:
            raise ValueError("Invalid auction window")


@dataclass(frozen=True)
class TradingSession:
    day: date
    opening: Auction
    closing: Auction

    def __post_init__(self):
        if type(self.day) is not date or self.opening.scheduled_fill >= self.closing.scheduled_fill:
            raise ValueError("Invalid trading session")

    def auction(self, order_type: OrderType) -> Auction:
        if order_type is OrderType.MARKET_ON_OPEN:
            return self.opening
        if order_type is OrderType.MARKET_ON_CLOSE:
            return self.closing
        raise ValueError("Unsupported order type")


@dataclass(frozen=True)
class TradingCalendar:
    version: str
    sessions: tuple[TradingSession, ...]

    def __post_init__(self):
        if not self.version or type(self.sessions) is not tuple or not self.sessions:
            raise ValueError("A versioned session sequence is required")
        for prior, current in zip(self.sessions, self.sessions[1:]):
            if prior.day >= current.day or prior.closing.scheduled_fill >= current.opening.scheduled_fill:
                raise ValueError("Sessions must be ordered and distinct")


@dataclass(frozen=True)
class OrderOpportunity:
    session: date
    order_type: OrderType
    send_at: datetime
    submission_cutoff: datetime
    earliest_fill: datetime

    def journal_record(self) -> dict:
        return {
            "session": self.session.isoformat(),
            "order_type": self.order_type.value,
            "send_at": self.send_at.isoformat(),
            "submission_cutoff": self.submission_cutoff.isoformat(),
            "earliest_fill": self.earliest_fill.isoformat(),
        }


def _opportunity(session: TradingSession, order_type: OrderType,
                 ready_at: datetime, deadline: datetime | None = None) -> OrderOpportunity | None:
    auction = session.auction(order_type)
    send_at = max(auction.submission_opens, ready_at)
    cutoff = auction.submission_cutoff if deadline is None else min(deadline, auction.submission_cutoff)
    if send_at >= cutoff:
        return None
    return OrderOpportunity(session.day, order_type, send_at, cutoff, auction.scheduled_fill)


def earliest_entry(calendar: TradingCalendar, order_type: OrderType, *, input_visible_at: datetime,
                   strategy_ready_at: datetime, risk_ready_at: datetime,
                   entry_deadline: datetime | None = None) -> OrderOpportunity | None:
    """Find the first eligible auction after the input, strategy and risk are ready."""
    visible, strategy, risk = map(_utc, (input_visible_at, strategy_ready_at, risk_ready_at))
    if strategy < visible or risk < strategy:
        raise ValueError("Decision prerequisites are out of sequence")
    deadline = _utc(entry_deadline) if entry_deadline is not None else None
    for session in calendar.sessions:
        candidate = _opportunity(session, order_type, risk, deadline)
        if candidate is not None:
            return candidate
    return None


@dataclass(frozen=True)
class ExitWindow:
    sessions: tuple[TradingSession, ...]
    order_type: OrderType
    position_opened_at: datetime

    @property
    def opens_at(self) -> datetime:
        return max(self.position_opened_at, self.sessions[0].auction(self.order_type).submission_opens)

    @property
    def cutoff(self) -> datetime:
        return self.sessions[-1].auction(self.order_type).submission_cutoff

    def next_opportunity(self, ready_at: datetime) -> OrderOpportunity | None:
        ready = max(_utc(ready_at), self.position_opened_at)
        for session in self.sessions:
            candidate = _opportunity(session, self.order_type, ready)
            if candidate is not None:
                return candidate
        return None


def planned_exit_window(calendar: TradingCalendar, first_fill_session: date,
                        first_fill_at: datetime, holding: HoldingClass,
                        order_type: OrderType) -> ExitWindow:
    """Count from the session of the first actual opening fill."""
    index = next((i for i, session in enumerate(calendar.sessions)
                  if session.day == first_fill_session), None)
    if index is None:
        raise ValueError("The opening fill session is outside the calendar")
    entry = calendar.sessions[index]
    filled_at = _utc(first_fill_at)
    if not entry.opening.scheduled_fill <= filled_at <= entry.closing.scheduled_fill:
        raise ValueError("The opening fill is outside the declared session")
    first, last = holding.value
    if index + last > len(calendar.sessions):
        raise ValueError("The calendar does not cover the holding period")
    sessions = calendar.sessions[index + first - 1:index + last]
    return ExitWindow(sessions, order_type, filled_at)


@dataclass(frozen=True)
class ExitRecord:
    kind: str
    opportunity: OrderOpportunity | None
    filled_at: datetime | None
    reason: str | None

    def journal_record(self) -> dict:
        return {
            "kind": self.kind,
            "intended": self.opportunity.journal_record() if self.opportunity else None,
            "filled_at": self.filled_at.isoformat() if self.filled_at else None,
            "reason": self.reason,
        }


def record_exit(window: ExitWindow, opportunity: OrderOpportunity | None, *,
                filled_at: datetime | None, reason: str | None) -> ExitRecord:
    """Keep the observed time and reason when the intended auction did not fill."""
    if opportunity is not None:
        if window.next_opportunity(opportunity.send_at) != opportunity:
            raise ValueError("The opportunity is outside the locked exit window")
    if filled_at is None:
        if not reason:
            raise ValueError("An unfilled exit requires a reason")
        return ExitRecord("unfilled", opportunity, None, reason)
    actual = _utc(filled_at)
    if actual < window.position_opened_at:
        raise ValueError("The reported fill precedes the opening fill")
    if opportunity is not None and actual < opportunity.earliest_fill:
        raise ValueError("The reported fill precedes the intended auction")
    if opportunity is not None and actual == opportunity.earliest_fill:
        return ExitRecord("filled", opportunity, actual, reason)
    if opportunity is None and actual < window.cutoff:
        raise ValueError("A fill without an opportunity must follow the expired window")
    if not reason:
        raise ValueError("A delayed fill requires a reason")
    return ExitRecord("delayed", opportunity, actual, reason)

def record_protective_exit(first_fill_at: datetime, filled_at: datetime, *, reason: str) -> ExitRecord:
    """Record a protective fill independently of the planned exit window."""
    actual = _utc(filled_at)
    if actual < _utc(first_fill_at) or not reason:
        raise ValueError("Protective exit requires a valid fill time and a reason")
    return ExitRecord("protective", None, actual, reason)
