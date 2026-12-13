"""Bound the daily OHLC outcomes for a long position open before the session."""
from dataclasses import dataclass
from decimal import Decimal
from datetime import datetime

from execution.trading_windows import TradingSession, _utc


@dataclass(frozen=True)
class ExitCosts:
    version: str
    exit_slippage_per_share: Decimal
    exit_fee: Decimal

    def __post_init__(self):
        if not self.version or any(type(value) is not Decimal or not value.is_finite() or value < 0
                                   for value in (self.exit_slippage_per_share, self.exit_fee)):
            raise ValueError("Nonnegative finite Decimal costs and a version are required")


@dataclass(frozen=True)
class DailyRange:
    open: Decimal
    high: Decimal
    low: Decimal

    def __post_init__(self):
        if any(type(value) is not Decimal or not value.is_finite() or value <= 0
               for value in (self.open, self.high, self.low)) or not self.low <= self.open <= self.high:
            raise ValueError("Invalid daily price range")


@dataclass(frozen=True)
class ProtectiveOutcome:
    trigger: str
    net_pnl: Decimal


@dataclass(frozen=True)
class ProtectiveBounds:
    cost_version: str
    outcomes: tuple[ProtectiveOutcome, ...]

    @property
    def pnl_interval(self) -> tuple[Decimal, Decimal] | None:
        values = [outcome.net_pnl for outcome in self.outcomes]
        return (min(values), max(values)) if values else None


def long_exit_bounds(session: TradingSession, *, opened_at: datetime, opening_cost: Decimal,
                     shares: int, stop: Decimal, target: Decimal, bar: DailyRange,
                     costs: ExitCosts) -> ProtectiveBounds:
    """Model stop-market slippage, target-limit execution and both intraday paths.

    Opening cost includes fees already incurred. When a gap crosses the stop,
    use the open before slippage. A target limit never fills below its limit.
    """
    if _utc(opened_at) >= session.opening.scheduled_fill:
        raise ValueError("The position must already be open before the daily bar")
    if (type(shares) is not int or shares <= 0
            or any(type(value) is not Decimal or not value.is_finite() or value <= 0
                   for value in (opening_cost, stop, target))
            or stop >= target):
        raise ValueError("Invalid position or protective prices")

    if bar.open <= stop:
        fills = (("stop", bar.open),)
    elif bar.open >= target:
        fills = (("target", bar.open),)
    else:
        fills = tuple((name, price) for name, price, touched in (
            ("stop", stop, bar.low <= stop), ("target", target, bar.high >= target),
        ) if touched)

    outcomes = []
    for trigger, price in fills:
        slipped = price - costs.exit_slippage_per_share
        execution_price = max(target if trigger == "target" else Decimal(0), slipped)
        net_pnl = execution_price * shares - costs.exit_fee - opening_cost
        outcomes.append(ProtectiveOutcome(trigger, net_pnl))
    return ProtectiveBounds(costs.version, tuple(outcomes))
