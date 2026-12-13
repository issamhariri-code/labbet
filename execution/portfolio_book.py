"""Atomic reservation and fill reconciliation for an isolated portfolio book."""
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from risk.portfolio import BuyCandidate, Holding, OpenOrder, Portfolio, RiskLimits, allocate_buys


def _wire(value) -> str:
    def encode(instant):
        if not isinstance(instant, datetime) or instant.utcoffset() is None:
            raise TypeError("Only timezone-aware instants are supported")
        return instant.astimezone(timezone.utc).isoformat()
    return json.dumps(value, default=encode, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _snapshot(raw: str) -> Portfolio:
    info = json.loads(raw)
    holdings = tuple(Holding(**dict(item, marked_at=datetime.fromisoformat(item["marked_at"])))
                     for item in info["holdings"])
    orders = tuple(OpenOrder(**item) for item in info["orders"])
    as_of = info.get("effective_at")
    return Portfolio(info["version"], info["cash_minor"], holdings, orders,
                     datetime.fromisoformat(as_of) if as_of is not None else None)


@dataclass(frozen=True)
class OrderEvent:
    event_id: str
    order_id: str
    at: datetime
    kind: str
    shares: int = 0
    price_minor: int = 0
    fee_minor: int = 0

    def __post_init__(self):
        if (not self.event_id or not self.order_id or not isinstance(self.at, datetime)
                or self.at.utcoffset() is None
                or self.kind not in {"fill", "unknown", "cancelled", "rejected"}
                or any(type(value) is not int or value < 0
                       for value in (self.shares, self.price_minor, self.fee_minor))):
            raise ValueError("Invalid execution event")
        if self.kind == "fill":
            if not self.shares or not self.price_minor:
                raise ValueError("A fill requires shares and price")
        elif any((self.shares, self.price_minor, self.fee_minor)):
            raise ValueError("Only a fill can contain execution amounts")


def _reconcile(snapshot: Portfolio, order: OpenOrder, event: OrderEvent) -> Portfolio:
    orders = [item for item in snapshot.orders if item.order_id != order.order_id]
    holdings = {item.instrument: item for item in snapshot.holdings}
    cash = snapshot.cash_minor
    if event.kind == "unknown":
        orders.append(replace(order, status="unknown"))
    elif event.kind == "fill":
        if event.shares > order.remaining or event.fee_minor > event.shares * order.fee_per_share_minor:
            raise ValueError("Fill exceeds reserved size or cost")
        position = holdings.get(order.instrument)
        value = event.shares * event.price_minor
        if order.side == "buy":
            if event.price_minor > order.limit_minor:
                raise ValueError("Buy fill exceeds order limit")
            cash -= value + event.fee_minor
            holdings[order.instrument] = (
                replace(position, shares=position.shares + event.shares) if position else
                Holding(order.instrument, event.shares, event.price_minor, event.at, 0)
            )
        else:
            if event.price_minor < order.limit_minor or position is None or event.shares > position.shares:
                raise ValueError("Invalid sell fill")
            cash += value - event.fee_minor
            remaining = position.shares - event.shares
            if remaining:
                holdings[order.instrument] = replace(position, shares=remaining)
            else:
                del holdings[order.instrument]
        if order.remaining > event.shares:
            orders.append(replace(order, remaining=order.remaining - event.shares, status="partial"))
    return Portfolio(snapshot.version + 1, cash,
                     tuple(sorted(holdings.values(), key=lambda item: item.instrument)),
                     tuple(sorted(orders, key=lambda item: item.order_id)), event.at.astimezone(timezone.utc))


class PortfolioBook:
    def __init__(self, path: Path):
        self.path = Path(path).absolute()

    @classmethod
    def create(cls, path: Path, initial: Portfolio):
        book = cls(path)
        # Exclusive file creation prevents an existing book being replaced.
        with book.path.open("xb"):
            pass
        with book._transaction() as db:
            db.execute("CREATE TABLE state (id INTEGER PRIMARY KEY CHECK(id=1), snapshot TEXT NOT NULL)")
            db.execute("CREATE TABLE decisions (id TEXT PRIMARY KEY, input TEXT NOT NULL, result TEXT NOT NULL)")
            db.execute("CREATE TABLE events (id TEXT PRIMARY KEY, input TEXT NOT NULL, result TEXT NOT NULL)")
            db.execute("CREATE TABLE order_times (id TEXT PRIMARY KEY, at TEXT NOT NULL)")
            db.execute("INSERT INTO state VALUES(1,?)", (_wire(asdict(initial)),))
        return book

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def _read(db) -> Portfolio:
        state, = db.execute("SELECT snapshot FROM state WHERE id=1").fetchone()
        return _snapshot(state)

    @staticmethod
    def _update(db, snapshot: Portfolio):
        db.execute("UPDATE state SET snapshot=? WHERE id=1", (_wire(asdict(snapshot)),))

    def snapshot(self) -> Portfolio:
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            return self._read(db)

    def allocate(self, *, decision_id: str, decision_at: datetime, expected_version: int,
                 candidates: tuple[BuyCandidate, ...], limits: RiskLimits) -> dict:
        if type(candidates) is not tuple:
            raise ValueError("Candidates must form an immutable batch")
        candidates = tuple(sorted(candidates, key=lambda item: (item.rank, item.instrument)))
        request = _wire(dict(version=expected_version, at=decision_at, limits=asdict(limits),
                             candidates=[asdict(item) for item in candidates]))
        with self._transaction() as db:
            prior = db.execute("SELECT input,result FROM decisions WHERE id=?", (decision_id,)).fetchone()
            if prior is not None:
                if prior[0] != request:
                    raise ValueError("Decision ID already bound to different inputs")
                return json.loads(prior[1])
            snapshot = self._read(db)
            if snapshot.version != expected_version:
                raise ValueError("Portfolio snapshot version changed")
            allocation = allocate_buys(snapshot, candidates, decision_id=decision_id,
                                       decision_at=decision_at, limits=limits)
            updated = replace(snapshot, version=snapshot.version + 1, orders=snapshot.orders + allocation.orders,
                              effective_at=decision_at.astimezone(timezone.utc))
            self._update(db, updated)
            db.executemany("INSERT INTO order_times VALUES(?,?)",
                [(order.order_id, decision_at.astimezone(timezone.utc).isoformat()) for order in allocation.orders])
            receipt = _wire(dict(decision_id=decision_id, decision_at=decision_at, frozen_snapshot=asdict(snapshot),
                                 new_version=updated.version, allocation=asdict(allocation)))
            db.execute("INSERT INTO decisions VALUES(?,?,?)", (decision_id, request, receipt))
            return json.loads(receipt)

    def reconcile(self, event: OrderEvent) -> Portfolio:
        request = _wire(asdict(event))
        with self._transaction() as db:
            prior = db.execute("SELECT input,result FROM events WHERE id=?", (event.event_id,)).fetchone()
            if prior is not None:
                if prior[0] != request:
                    raise ValueError("Event ID already bound to a different event")
                return _snapshot(prior[1])
            snapshot = self._read(db)
            order = next((item for item in snapshot.orders if item.order_id == event.order_id), None)
            if order is None:
                raise ValueError("Event has no open order")
            last = db.execute("SELECT at FROM order_times WHERE id=?", (order.order_id,)).fetchone()
            if last is not None and event.at < datetime.fromisoformat(last[0]):
                raise ValueError("Event precedes the latest order observation")
            if snapshot.effective_at is not None and event.at.astimezone(timezone.utc) < snapshot.effective_at:
                raise ValueError("Event precedes the portfolio snapshot")
            updated = _reconcile(snapshot, order, event)
            self._update(db, updated)
            db.execute("INSERT INTO order_times VALUES(?,?) ON CONFLICT(id) DO UPDATE SET at=excluded.at",
                       (order.order_id, event.at.astimezone(timezone.utc).isoformat()))
            db.execute("INSERT INTO events VALUES(?,?,?)", (event.event_id, request, _wire(asdict(updated))))
            return updated
