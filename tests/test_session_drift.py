from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
import unittest

from strategies.session_drift import measure


def row(day, opening, close):
    return SimpleNamespace(trade_date=day, open_price=Decimal(opening), close_price=Decimal(close))


class DriftTests(unittest.TestCase):
    def setUp(self):
        self.days = tuple(date(2026, 11, i) for i in (2, 3, 4, 5, 6, 9))
        self.at = date(2026, 11, 10)
        self.rows = [row(day, 10, 10) for day in self.days]

    def read(self):
        return measure(self.at, self.days, tuple(self.rows))

    def test_gap_up_and_falling_session(self):
        self.rows[-1] = row(self.days[-1], 13, 11)
        signal = self.read()
        self.assertEqual((signal.intraday, signal.overnight, signal.close_change), (-2, 3, 1))
        self.assertFalse(signal.candidate)
        self.assertTrue(signal.reference)

    def test_gap_down_and_rising_session(self):
        self.rows[-1] = row(self.days[-1], 8, 9)
        signal = self.read()
        self.assertTrue(signal.candidate)
        self.assertFalse(signal.reference)

    def test_anchor_open_ignored_and_strict_zero(self):
        self.rows[0] = row(self.days[0], 1, 10)
        self.rows[1] = row(self.days[1], 9, 10)
        self.rows[-1] = row(self.days[-1], 11, 10)
        self.assertFalse(self.read().candidate)
        self.rows[-1] = row(self.days[-1], "10.999999", 10)
        self.assertTrue(self.read().candidate)

    def test_gap_is_unknown_at_every_position(self):
        for index in range(6):
            rows = self.rows.copy()
            rows[index] = None
            self.assertIsNone(measure(self.at, self.days, tuple(rows)))

    def test_future_duplicate_or_wrong_day_rejected(self):
        for last in (self.at, self.at + timedelta(days=1), self.days[-2]):
            with self.assertRaises(ValueError):
                measure(self.at, self.days[:-1] + (last,), tuple(self.rows))
        self.rows.reverse()
        with self.assertRaises(ValueError):
            self.read()

    def test_invalid_prices_rejected(self):
        for bad in (0, -1, "NaN", "Infinity", 1.0):
            self.rows[2].open_price = bad if type(bad) is float else Decimal(bad)
            with self.assertRaises(ValueError):
                self.read()
