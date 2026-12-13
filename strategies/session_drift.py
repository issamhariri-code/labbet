"""Research signals from six previous sessions on one verified price basis."""
from dataclasses import dataclass
from datetime import date
from decimal import Context, Decimal, Inexact, localcontext


VERSION = "onds-session-drift-5-v1"


@dataclass(frozen=True)
class Drift:
    intraday: Decimal
    overnight: Decimal
    close_change: Decimal

    @property
    def candidate(self) -> bool:
        return self.intraday > 0

    @property
    def reference(self) -> bool:
        return self.close_change > 0


def measure(decision: date, required: tuple[date, ...], rows: tuple) -> Drift | None:
    """The caller supplies the six sessions from the frozen exchange calendar."""
    if len(required) != 6 or tuple(sorted(set(required))) != required or required[-1] >= decision:
        raise ValueError("invalid_prior_sessions")
    if len(rows) != len(required):
        raise ValueError("unaligned_history")
    for day, row in zip(required, rows, strict=True):
        if row is None:
            continue
        if row.trade_date != day:
            raise ValueError("unexpected_session")
        for value in (row.open_price, row.close_price):
            if type(value) is not Decimal or not value.is_finite() or value <= 0:
                raise ValueError("invalid_price")
    if any(row is None for row in rows):
        return None

    with localcontext(Context(prec=50)) as context:
        context.traps[Inexact] = True
        intraday = sum(row.close_price - row.open_price for row in rows[1:])
        overnight = sum(row.open_price - prior.close_price for prior, row in zip(rows, rows[1:]))
        change = rows[-1].close_price - rows[0].close_price
        if intraday + overnight != change:
            raise ArithmeticError("inconsistent_price_path")
        return Drift(intraday, overnight, change)
