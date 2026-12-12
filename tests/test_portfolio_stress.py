from unittest import TestCase

from risk.portfolio import Holding, OpenOrder, Portfolio
from risk.portfolio_stress import joint_shock
from test_portfolio_allocation import NOW


class PortfolioStressTests(TestCase):
    def test_joint_shock_preserves_both_losses_and_unliquidated_shares(self):
        snapshot = Portfolio(0, 10_000, (
            Holding("ONDS", 10, 500, NOW, 8),
            Holding("AAPL", 20, 1_000, NOW, 20),
        ), (OpenOrder("pending", "MSFT", "buy", 2, 1_000, 10, "unknown"),))
        result = joint_shock(snapshot, price_drop_bps=2_000, liquidity_drop_bps=5_000)
        self.assertEqual([(h.instrument, h.stressed_value_minor,h.sellable_shares,h.unsold_shares)
                          for h in result.holdings], [("AAPL",16_000,10,10), ("ONDS",4_000,4,6)])
        self.assertEqual((result.portfolio_loss_minor, result.reserved_cash_minor,
                          result.liquidatable_value_minor), (5_000,2_020,9_600))
        self.assertEqual(snapshot.free_cash_minor, 7_980)

    def test_full_liquidity_shock_leaves_no_assumed_sale_proceeds(self):
        holding = Holding("AAPL", 20, 1_000, NOW, 20)
        result = joint_shock(Portfolio(0, 0, (holding,)), price_drop_bps=0, liquidity_drop_bps=10_000)
        self.assertEqual((result.portfolio_loss_minor, result.liquidatable_value_minor), (0,0))
        self.assertEqual(result.holdings[0].unsold_shares, 20)
