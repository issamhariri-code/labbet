from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase

from execution.portfolio_book import OrderEvent, PortfolioBook
from risk.portfolio import Holding, OpenOrder, Portfolio
from test_portfolio_allocation import LIMITS, NOW, buy


class PortfolioBookTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "portfolio.sqlite"
        self.book = PortfolioBook.create(self.path, Portfolio(0, 10_000))

    def allocate(self, book=None, key="batch", candidates=None, version=0, at=NOW):
        book = self.book if book is None else book
        return book.allocate(decision_id=key, decision_at=at, expected_version=version,
                             candidates=(buy("AAPL"), buy("ONDS")) if candidates is None else candidates,
                             limits=LIMITS)

    def test_restart_replays_atomic_decision_without_reserving_twice(self):
        original = self.allocate()
        reopened = PortfolioBook(self.path)
        self.assertEqual(self.allocate(reopened, candidates=(buy("ONDS"), buy("AAPL"))), original)
        self.assertEqual(reopened.snapshot().free_cash_minor, 4_900)
        self.assertEqual(original["frozen_snapshot"]["cash_minor"], 10_000)
        with self.assertRaisesRegex(ValueError, "different inputs"):
            self.allocate(reopened, candidates=(buy("MSFT"),))
        self.assertEqual(reopened.snapshot().version, 1)

    def test_two_writers_same_snapshot_allow_one_commit_even_with_two_decision_ids(self):
        start = Barrier(2)
        def worker(key):
            start.wait(timeout=5)
            try:
                return self.allocate(PortfolioBook(self.path), key=key)
            except ValueError as error:
                return str(error)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(worker, ("a", "b")))
        self.assertEqual(sum(isinstance(item, dict) for item in outcomes), 1)
        self.assertIn("Portfolio snapshot version changed", outcomes)
        self.assertEqual(self.book.snapshot().free_cash_minor, 4_900)

    def test_unknown_partial_fill_duplicate_and_cancel_preserve_residual_reservation(self):
        order_id = self.allocate()["allocation"]["orders"][0]["order_id"]
        unknown = OrderEvent("sent-unknown", order_id, NOW + timedelta(seconds=1), "unknown")
        self.assertEqual(self.book.reconcile(unknown).orders[0].reservation, 5_100)
        partial = OrderEvent("fill-1", order_id, NOW + timedelta(seconds=2), "fill", 2, 980, 25)
        reopened = PortfolioBook(self.path)
        after = reopened.reconcile(partial)
        self.assertEqual((after.cash_minor, after.orders[0].reservation, after.free_cash_minor),
                         (8_015, 3_060, 4_955))
        self.assertEqual((after.holdings[0].shares, after.orders[0].status), (2, "partial"))
        self.assertEqual(reopened.reconcile(partial), after)
        with self.assertRaisesRegex(ValueError, "different event"):
            reopened.reconcile(replace(partial, price_minor=990))
        with self.assertRaisesRegex(ValueError, "precedes"):
            reopened.reconcile(replace(unknown, event_id="stale"))
        invalid = replace(partial, event_id="too-much", shares=4)
        with self.assertRaisesRegex(ValueError, "exceeds"):
            reopened.reconcile(invalid)
        self.assertEqual(reopened.snapshot(), after)
        final = reopened.reconcile(OrderEvent("cancel", order_id, NOW + timedelta(seconds=3), "cancelled"))
        self.assertEqual((final.cash_minor, final.free_cash_minor, final.orders), (8_015, 8_015, ()))

    def test_only_confirmed_sale_proceeds_add_cash(self):
        path = self.path.with_name("sale.sqlite")
        holding = Holding("AAPL", 10, 1_000, NOW, 10)
        pending = OpenOrder("sell", "AAPL", "sell", 10, 1_000, 20)
        book = PortfolioBook.create(path, Portfolio(0, 4_000, (holding,), (pending,)))
        receipt = self.allocate(book, candidates=(buy("ONDS"),))
        self.assertEqual(receipt["allocation"]["rows"][0]["reason"], "cash")
        result = book.reconcile(OrderEvent("sale-fill", "sell", NOW + timedelta(seconds=1), "fill", 4, 1_000, 40))
        self.assertEqual((result.cash_minor, result.holdings[0].shares, result.orders[0].remaining),
                         (7_960, 6, 6))
        with self.assertRaisesRegex(ValueError, "precedes the portfolio"):
            self.allocate(book, key="too-early", candidates=(buy("ONDS"),), version=2)
        self.assertEqual(self.allocate(book, key="later", candidates=(buy("ONDS"),), version=2,
                                      at=NOW + timedelta(seconds=2))
                         ["allocation"]["rows"][0]["reason"], "reserved")
