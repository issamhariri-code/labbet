"""Bind strategy timing to an audited archive selection before any execution."""
from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import Enum

from api_history_selection import (
    HistoricalSelection, capture_visible_price_selection, read_price_group_selection,
)
from execution.trading_windows import (
    ExitWindow, HoldingClass, OrderOpportunity, OrderType, TradingCalendar, earliest_entry,
    planned_exit_window, _utc,
)


class InputOrigin(Enum):
    CAPTURED = "captured"
    RECONSTRUCTED = "reconstructed"


@dataclass(frozen=True)
class StrategyTiming:
    version: str
    calendar: TradingCalendar
    entry_order: OrderType
    exit_order: OrderType
    holding: HoldingClass
    entry_deadline: datetime

    def __post_init__(self):
        object.__setattr__(self, "entry_deadline", _utc(self.entry_deadline))
        if not self.version or not isinstance(self.entry_order, OrderType) or not isinstance(
                self.exit_order, OrderType) or not isinstance(self.holding, HoldingClass):
            raise ValueError("A versioned strategy timing policy is required")


@dataclass(frozen=True)
class BoundDecision:
    timing: StrategyTiming
    origin: InputOrigin
    archive: HistoricalSelection

    @property
    def decision_at(self) -> datetime:
        return self.archive.prices[0].cutoff

    def entry(self, *, strategy_ready_at: datetime, risk_ready_at: datetime) -> OrderOpportunity | None:
        return earliest_entry(self.timing.calendar, self.timing.entry_order,
                              input_visible_at=self.decision_at, strategy_ready_at=strategy_ready_at,
                              risk_ready_at=risk_ready_at, entry_deadline=self.timing.entry_deadline)


    def planned_exit(self, *, first_fill_session: date, first_fill_at: datetime) -> ExitWindow:
        return planned_exit_window(self.timing.calendar, first_fill_session, first_fill_at,
                                   self.timing.holding, self.timing.exit_order)

    def entry_record(self, *, strategy_ready_at: datetime, risk_ready_at: datetime) -> dict:
        """Return the input proof, timing policy and resulting opportunity for a journal."""
        opportunity = self.entry(strategy_ready_at=strategy_ready_at, risk_ready_at=risk_ready_at)
        return {
            "version": "labbet.decision-timing.v1",
            "strategy_version": self.timing.version,
            "calendar_version": self.timing.calendar.version,
            "input_origin": self.origin.value,
            "decision_at": self.decision_at.isoformat(),
            "strategy_ready_at": strategy_ready_at.astimezone(timezone.utc).isoformat(),
            "risk_ready_at": risk_ready_at.astimezone(timezone.utc).isoformat(),
            "entry_order": self.timing.entry_order.value,
            "entry_deadline": self.timing.entry_deadline.isoformat(),
            "exit_order": self.timing.exit_order.value,
            "holding_sessions": self.timing.holding.value,
            "archive_receipt": self.archive.receipt.decode("ascii"),
            "archive_receipt_sha256": self.archive.receipt_sha256,
            "entry": opportunity.journal_record() if opportunity else None,
        }


def capture_decision(connection, *, streams, timing: StrategyTiming) -> BoundDecision:
    selection = capture_visible_price_selection(connection, streams=streams)
    return BoundDecision(timing, InputOrigin.CAPTURED, selection)


def reconstruct_decision(connection, *, streams, timing: StrategyTiming, cutoff: datetime) -> BoundDecision:
    selection = read_price_group_selection(connection, streams=streams, cutoff=cutoff)
    return BoundDecision(timing, InputOrigin.RECONSTRUCTED, selection)


def opening_volume_cap(decision: BoundDecision, entry: OrderOpportunity, *,
                       source_id: str, instrument_id: str, contract_hash: str,
                       participation_bps: int) -> int:
    """Size against the latest eligible completed session in the decision receipt."""
    if entry.order_type is not OrderType.MARKET_ON_OPEN or decision.timing.entry_order is not entry.order_type:
        raise ValueError("An opening auction is required")
    if type(participation_bps) is not int or not 0 <= participation_bps <= 10_000:
        raise ValueError("Participation must be an integer number of basis points")
    if entry.send_at < decision.decision_at:
        raise ValueError("The opening order precedes its input")
    identity = (source_id, instrument_id, contract_hash)
    for stream in decision.archive.prices:
        if (stream.source_id, stream.instrument_id, stream.contract_hash) == identity:
            previous = next((row for row in reversed(stream.prices) if row.trade_date < entry.session), None)
            if previous is not None:
                return previous.volume * participation_bps // 10_000
            break
    raise ValueError("No previous-session volume is bound for the instrument")
