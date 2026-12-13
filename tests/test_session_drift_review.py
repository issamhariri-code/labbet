from datetime import date
from decimal import Decimal
from types import SimpleNamespace
import unittest

from review.session_drift import evaluate_drift, selection_effect
from test_session_drift import row


class DriftReviewTests(unittest.TestCase):
    def setUp(self):
        dates = [date(2026, 11, i) for i in (2, 3, 4, 5, 6, 9, 10, 11)]
        keys = [d.isoformat() for d in dates]
        self.days = [dict(session=keys[i], outcome_session=keys[i], signal_sessions=keys[i-6:i])
                     for i in (6, 7)]
        self.bars = {d.isoformat(): row(d, 10, 10) for d in dates}
        self.bars[keys[5]] = row(dates[5], 13, 11)
        self.bars[keys[6]] = row(dates[6], 5, 9)
        self.bars[keys[7]] = row(dates[7], 10, 12)
        self.costs = dict(entry_bps=10, exit_bps=10)

    def score(self):
        return evaluate_drift(self.days, self.bars, self.costs)

    def test_paired_contributions_after_cost_and_fixed_denominator(self):
        result = self.score()
        self.assertEqual((result["session_only"], result["close_only"]), (1, 1))
        self.assertEqual(result["session_only_delta_usd"], "1.978")
        self.assertEqual(result["close_only_delta_usd"], "-3.986")
        self.assertEqual(result["delta_per_decision_usd"], "-1.004000000")
        self.assertEqual(result["totals"]["flat"]["net_total_usd"], "0")
        self.assertEqual(result["min_delta_after_omitting_one_day_usd"], "-3.986")

    def test_future_and_outcome_do_not_drive_decision(self):
        before = self.score()["decisions"][0]
        self.days.pop()
        self.bars.pop("2026-11-11")
        self.bars["2026-11-10"].close_price = Decimal(30)
        after = self.score()["decisions"][0]
        self.assertNotEqual(before["net_usd"], after["net_usd"])
        for key in ("intraday_buy", "close_buy"):
            self.assertEqual(before[key], after[key])

    def test_missing_input_or_exit_stops_comparison(self):
        for key in ("2026-11-02", "2026-11-11"):
            bar = self.bars.pop(key)
            result = self.score()
            self.assertEqual(result["planned"], 2)
            self.assertEqual(result["status"], "insufficient_evidence")
            self.assertNotIn("delta_usd", result)
            self.bars[key] = bar

    def test_month_control_preserves_monthly_buys_and_marks_uninformative(self):
        legs = [SimpleNamespace(net=Decimal(n)) for n in (1, 3, 40, 60)]
        groups = [1, 1, 2, 2]
        result = selection_effect(groups, [True, False, False, False], legs)
        self.assertEqual(result["expected_usd"], "2.000000000")
        self.assertEqual(result["excess_usd"], "-1.000000000")
        for flags in ([False]*4, [True]*4, [False, False, True, True]):
            self.assertIsNone(selection_effect(groups, flags, legs)["excess_usd"])

    def test_misaligned_dates_rejected(self):
        self.days.reverse()
        with self.assertRaises(ValueError):
            self.score()
        self.days.reverse()
        self.days[0]["outcome_session"] = self.days[1]["session"]
        with self.assertRaises(ValueError):
            self.score()
