"""Deterministic batch allocation against one frozen, single-currency portfolio."""
from dataclasses import dataclass
from datetime import datetime, timezone


def _integer(value: int, minimum: int = 0) -> bool:
    return type(value) is int and value >= minimum


def _aware(instant: datetime) -> bool:
    return isinstance(instant, datetime) and instant.utcoffset() is not None


@dataclass(frozen=True)
class Holding:
    instrument: str
    shares: int
    mark_minor: int
    marked_at: datetime
    sellable_shares: int

    def __post_init__(self):
        if (not self.instrument or not _integer(self.shares, 1) or not _integer(self.mark_minor, 1)
                or not _aware(self.marked_at) or not _integer(self.sellable_shares)):
            raise ValueError("Invalid holding")


@dataclass(frozen=True)
class OpenOrder:
    order_id: str
    instrument: str
    side: str
    remaining: int
    limit_minor: int
    fee_per_share_minor: int
    status: str = "open"

    def __post_init__(self):
        if (not self.order_id or not self.instrument or self.side not in {"buy", "sell"}
                or self.status not in {"open", "partial", "unknown"}
                or not _integer(self.remaining, 1) or not _integer(self.limit_minor, 1)
                or not _integer(self.fee_per_share_minor)
                or (self.side == "sell" and self.fee_per_share_minor > self.limit_minor)):
            raise ValueError("Invalid open order")

    @property
    def reservation(self) -> int:
        return self.remaining * (self.limit_minor + self.fee_per_share_minor) if self.side == "buy" else 0


@dataclass(frozen=True)
class Portfolio:
    version: int
    cash_minor: int
    holdings: tuple[Holding, ...] = ()
    orders: tuple[OpenOrder, ...] = ()
    effective_at: datetime | None = None

    def __post_init__(self):
        if (not _integer(self.version) or not _integer(self.cash_minor)
                or type(self.holdings) is not tuple or type(self.orders) is not tuple
                or len({h.instrument for h in self.holdings}) != len(self.holdings)
                or len({o.order_id for o in self.orders}) != len(self.orders)
                or self.free_cash_minor < 0
                or (self.effective_at is not None and not _aware(self.effective_at))):
            raise ValueError("Invalid portfolio snapshot")
        positions = {h.instrument: h.shares for h in self.holdings}
        sell_shares = {}
        for order in self.orders:
            if order.side == "sell":
                sell_shares[order.instrument] = sell_shares.get(order.instrument, 0) + order.remaining
        if any(shares > positions.get(instrument, 0) for instrument, shares in sell_shares.items()):
            raise ValueError("Open sell exceeds the holding")

    @property
    def free_cash_minor(self) -> int:
        return self.cash_minor - sum(order.reservation for order in self.orders)


@dataclass(frozen=True)
class BuyCandidate:
    instrument: str
    rank: int
    shares: int
    limit_minor: int
    fee_per_share_minor: int
    input_visible_at: datetime | None

    def __post_init__(self):
        if (not self.instrument or not _integer(self.rank, 1) or not _integer(self.shares, 1)
                or not _integer(self.limit_minor, 1) or not _integer(self.fee_per_share_minor)
                or (self.input_visible_at is not None and not _aware(self.input_visible_at))):
            raise ValueError("Invalid buy candidate")


@dataclass(frozen=True)
class RiskLimits:
    version: str
    max_gross_minor: int
    max_instrument_minor: int
    max_input_age_seconds: int

    def __post_init__(self):
        if (not self.version or not _integer(self.max_instrument_minor, 1)
                or not _integer(self.max_gross_minor, self.max_instrument_minor)
                or not _integer(self.max_input_age_seconds, 1)):
            raise ValueError("Invalid portfolio limits")


@dataclass(frozen=True)
class Allocation:
    instrument: str
    reason: str
    reserved_minor: int = 0
    order_id: str | None = None


@dataclass(frozen=True)
class HoldingReview:
    instrument: str
    valuation: str
    exposure_minor: int


@dataclass(frozen=True)
class BatchAllocation:
    rows: tuple[Allocation, ...]
    orders: tuple[OpenOrder, ...]
    holdings: tuple[HoldingReview, ...]


def _fresh(visible_at: datetime | None, decision_at: datetime, limits: RiskLimits) -> bool:
    return (visible_at is not None
            and 0 <= (decision_at.astimezone(timezone.utc) -
                      visible_at.astimezone(timezone.utc)).total_seconds() <= limits.max_input_age_seconds)


def allocate_buys(snapshot: Portfolio, candidates: tuple[BuyCandidate, ...], *,
                  decision_id: str, decision_at: datetime, limits: RiskLimits) -> BatchAllocation:
    """Rank the complete batch first. Resolve ties by instrument. Reserve whole orders."""
    if (not decision_id or not _aware(decision_at) or type(candidates) is not tuple
            or len({candidate.instrument for candidate in candidates}) != len(candidates)):
        raise ValueError("A complete uniquely keyed decision batch is required")
    if snapshot.effective_at is not None and decision_at.astimezone(timezone.utc) < snapshot.effective_at.astimezone(timezone.utc):
        raise ValueError("Decision precedes the portfolio snapshot")
    holdings = tuple(HoldingReview(h.instrument,
        "current" if _fresh(h.marked_at, decision_at, limits) else "uncertain",
        h.shares * h.mark_minor) for h in sorted(snapshot.holdings, key=lambda h: h.instrument))
    exposure = {h.instrument: h.exposure_minor for h in holdings}
    pending = {order.instrument for order in snapshot.orders}
    for order in snapshot.orders:
        if order.side == "buy":
            exposure[order.instrument] = exposure.get(order.instrument, 0) + order.remaining * order.limit_minor
    free = snapshot.free_cash_minor
    gross = sum(exposure.values())
    valuations_current = all(holding.valuation == "current" for holding in holdings)
    allocations, orders = [], []
    for candidate in sorted(candidates, key=lambda c: (c.rank, c.instrument)):
        value = candidate.shares * candidate.limit_minor
        reserve = value + candidate.shares * candidate.fee_per_share_minor
        instrument = candidate.instrument
        if not _fresh(candidate.input_visible_at, decision_at, limits):
            reason = "input_unavailable"
        elif not valuations_current:
            reason = "portfolio_valuation_uncertain"
        elif instrument in pending:
            reason = "open_order_conflict"
        elif reserve > free:
            reason = "cash"
        elif exposure.get(instrument, 0) + value > limits.max_instrument_minor:
            reason = "concentration"
        elif gross + value > limits.max_gross_minor:
            reason = "gross_exposure"
        else:
            order = OpenOrder(f"{decision_id}:{len(orders)}", instrument, "buy", candidate.shares,
                              candidate.limit_minor, candidate.fee_per_share_minor)
            orders.append(order)
            allocations.append(Allocation(instrument, "reserved", reserve, order.order_id))
            exposure[instrument] = exposure.get(instrument, 0) + value
            free -= reserve
            gross += value
            continue
        allocations.append(Allocation(instrument, reason))
    return BatchAllocation(tuple(allocations), tuple(orders), holdings)
