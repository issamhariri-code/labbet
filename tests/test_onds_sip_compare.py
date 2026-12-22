"""Synthetic tests; no account or external data."""
from datetime import date
from decimal import Decimal as D
import unittest

from review.onds_sip_compare import compare


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.days = (date(2021, 1, 4), date(2021, 1, 5))
        self.rows = [(day, D("10"), D("12"), D("9"), D("11"), 1000)
                     for day in self.days]

    def test_exact_and_thresholds(self):
        other = list(self.rows)
        other[0] = (self.days[0], D("10.01"), D("12"), D("9"), D("11.02"), 990)
        result = compare(self.days, self.rows, other)
        self.assertEqual(result["price_fields_over_one_cent"], 1)
        self.assertEqual(result["fields"]["open"]["different"], 1)
        self.assertEqual(result["volume_within_one_percent_of_sip"], 1)
        self.assertEqual(result["sessions"], 2)

    def test_missing_duplicate_or_reordered_dates_stop(self):
        for rows in (self.rows[:1], self.rows[::-1], [self.rows[0], self.rows[0]]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                compare(self.days, self.rows, rows)

    def test_bad_values_stop(self):
        for bad in (D("NaN"), D("-1"), D("13")):
            rows = list(self.rows)
            rows[0] = (self.days[0], bad, D("12"), D("9"), D("11"), 1000)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                compare(self.days, self.rows, rows)

    def test_volume_and_calendar_stop(self):
        rows = list(self.rows)
        rows[0] = (*rows[0][:5], True)
        with self.assertRaises(ValueError):
            compare(self.days, self.rows, rows)
        with self.assertRaises(ValueError):
            compare((self.days[0], self.days[0]), self.rows, self.rows)


if __name__ == "__main__":
    unittest.main()
