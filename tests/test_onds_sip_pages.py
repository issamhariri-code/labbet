"""Network-free pagination tests."""
from datetime import date
from decimal import Decimal
import unittest
from review.onds_sip_pages import decode_page, read_pages


def bar(day):
    return {"t": day + "T05:00:00Z", "o": 10, "h": 12, "l": 9, "c": 11, "v": 100}


class PagesTests(unittest.TestCase):
    def setUp(self):
        self.days = (date(2021, 1, 4), date(2021, 1, 5))

    def test_two_pages(self):
        pages = {None: {"symbol": "ONDS", "bars": [bar("2021-01-04")], "next_page_token": "next"},
                 "next": {"symbol": "ONDS", "bars": [bar("2021-01-05")], "next_page_token": None}}
        self.assertEqual(len(read_pages(pages.__getitem__, self.days, 2)), 2)

    def test_repeated_token_and_limit(self):
        page = {"symbol": "ONDS", "bars": [], "next_page_token": "repeat"}
        with self.assertRaises(ValueError):
            read_pages(lambda _: page, self.days, 3)
        with self.assertRaises(ValueError):
            read_pages(lambda _: page, self.days, 1)

    def test_missing_and_duplicate_dates(self):
        for bars in ([bar("2021-01-04")], [bar("2021-01-04"), bar("2021-01-04")]):
            with self.subTest(bars=bars), self.assertRaises(ValueError):
                read_pages(lambda _: {"symbol": "ONDS", "bars": bars, "next_page_token": None}, self.days, 1)

    def test_exact_decimal_and_rejected_json(self):
        self.assertEqual(decode_page(b'{"price":0.123456789123}')["price"],
                         Decimal("0.123456789123"))
        for raw in (b'{"x":1,"x":2}', b'{"x":NaN}', b'not-json'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                decode_page(raw)

    def test_wrong_symbol_rejected(self):
        with self.assertRaises(ValueError):
            read_pages(lambda _: {"symbol": "OTHER", "bars": [],
                                 "next_page_token": None}, self.days, 1)

    def test_timezone_is_required(self):
        item = bar("2021-01-04")
        item["t"] = "2021-01-04T00:00:00"
        with self.assertRaises(ValueError):
            read_pages(lambda _: {"symbol": "ONDS", "bars": [item], "next_page_token": None}, self.days[:1], 1)


if __name__ == "__main__":
    unittest.main()
