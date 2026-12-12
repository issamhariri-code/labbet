"""Apply a joint downside price and exit-liquidity shock to frozen holdings."""
from dataclasses import dataclass

from risk.portfolio import Portfolio


@dataclass(frozen=True)
class HoldingShock:
    instrument: str
    marked_value_minor: int
    stressed_value_minor: int
    sellable_shares: int
    unsold_shares: int


@dataclass(frozen=True)
class PortfolioShock:
    holdings: tuple[HoldingShock, ...]
    portfolio_loss_minor: int
    reserved_cash_minor: int
    liquidatable_value_minor: int


def joint_shock(snapshot: Portfolio, *, price_drop_bps: int, liquidity_drop_bps: int) -> PortfolioShock:
    if any(type(drop) is not int or not 0 <= drop <= 10_000 for drop in (price_drop_bps, liquidity_drop_bps)):
        raise ValueError("Shock values must be integer basis points")
    rows = []
    proceeds = 0
    for holding in sorted(snapshot.holdings, key=lambda item: item.instrument):
        price = holding.mark_minor * (10_000 - price_drop_bps) // 10_000
        capacity = holding.sellable_shares * (10_000 - liquidity_drop_bps) // 10_000
        sellable = min(holding.shares, capacity)
        rows.append(HoldingShock(holding.instrument, holding.shares * holding.mark_minor,
                                 holding.shares * price, sellable, holding.shares - sellable))
        proceeds += sellable * price
    return PortfolioShock(tuple(rows), sum(row.marked_value_minor - row.stressed_value_minor for row in rows),
                          snapshot.cash_minor - snapshot.free_cash_minor, proceeds)
