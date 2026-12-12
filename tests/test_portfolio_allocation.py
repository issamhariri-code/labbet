from datetime import datetime, timedelta, timezone
from unittest import TestCase

from risk.portfolio import BuyCandidate, Holding, OpenOrder, Portfolio, RiskLimits, allocate_buys


NOW = datetime(2026, 12, 11, 17, tzinfo=timezone.utc)
LIMITS = RiskLimits("test-limits-v1", 25_000, 20_000, 120)


def buy(instrument, *, rank=1, shares=5, price=1_000, fee=20, visible=NOW):
    return BuyCandidate(instrument, rank, shares, price, fee, visible)


def allocate(snapshot, *candidates, limits=LIMITS):
    return allocate_buys(snapshot, candidates, decision_id="batch-1", decision_at=NOW, limits=limits)


class PortfolioAllocationTests(TestCase):
    def test_two_individually_affordable_orders_exceed_shared_cash_only_with_fees(self):
        snapshot = Portfolio(0, 10_000)
        aapl, onds = buy("AAPL"), buy("ONDS")
        self.assertEqual(allocate(snapshot, aapl).rows[0].reserved_minor, 5_100)
        self.assertEqual(allocate(snapshot, onds).rows[0].reserved_minor, 5_100)

        result = allocate(snapshot, aapl, onds)
        self.assertEqual(result, allocate(snapshot, onds, aapl))
        self.assertEqual([(row.instrument, row.reason) for row in result.rows],
                         [("AAPL", "reserved"), ("ONDS", "cash")])
        self.assertEqual(sum(order.reservation for order in result.orders), 5_100)
        self.assertEqual(allocate(snapshot, aapl, buy("ONDS", rank=1, fee=0)).rows[1].reason, "cash")
        self.assertEqual(allocate(snapshot, buy("AAPL", fee=0), buy("ONDS", fee=0)).rows[1].reason, "reserved")

    def test_rank_precedes_instrument_tie_break_and_duplicate_candidate_is_rejected(self):
        snapshot = Portfolio(0, 10_000)
        result = allocate(snapshot, buy("AAPL", rank=2), buy("ONDS", rank=1))
        self.assertEqual(result.orders[0].instrument, "ONDS")
        with self.assertRaises(ValueError):
            allocate(snapshot, buy("ONDS"), buy("ONDS", rank=2))

    def test_pending_sale_creates_no_buying_power(self):
        snapshot = Portfolio(0, 4_000, (Holding("AAPL", 10, 1_000, NOW, 10),),
                             (OpenOrder("pending-sale", "AAPL", "sell", 10, 1_000, 20),))
        result = allocate(snapshot, buy("ONDS"))
        self.assertEqual(snapshot.free_cash_minor, 4_000)
        self.assertEqual(result.rows[0].reason, "cash")

    def test_future_onds_blocks_only_its_entry_and_open_aapl_remains_under_review(self):
        snapshot = Portfolio(0, 10_000, (Holding("AAPL", 5, 1_100, NOW, 5),))
        result = allocate(snapshot, buy("ONDS", visible=NOW + timedelta(seconds=1)), buy("MSFT"))
        self.assertEqual({row.instrument:row.reason for row in result.rows},
                         {"MSFT":"reserved", "ONDS":"input_unavailable"})
        self.assertEqual([(row.instrument,row.valuation,row.exposure_minor) for row in result.holdings],
                         [("AAPL","current",5_500)])

    def test_existing_holdings_and_pending_buys_count_towards_limits(self):
        snapshot = Portfolio(0, 20_000, (Holding("AAPL", 5, 1_000, NOW, 5),),
                             (OpenOrder("pending", "MSFT", "buy", 5, 1_000, 20),))
        limits = RiskLimits("low", 14_000, 9_000, 120)
        result = allocate(snapshot, buy("AAPL"), buy("MSFT"), buy("ONDS"), limits=limits)
        self.assertEqual({row.instrument:row.reason for row in result.rows},
                         {"AAPL":"concentration", "MSFT":"open_order_conflict", "ONDS":"gross_exposure"})
