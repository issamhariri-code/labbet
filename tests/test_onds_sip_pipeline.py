"""Synthetic orchestration checks; no network or private account."""
from datetime import date
import unittest
from review.onds_sip_pipeline import compare_observations


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.days = (date(2021, 1, 4),)
        self.twelve = {"status": "ok", "meta": {"symbol": "ONDS", "interval": "1day",
            "currency": "USD", "exchange_timezone": "America/New_York",
            "exchange": "NASDAQ", "mic_code": "XNCM", "type": "Common Stock"},
            "values": [{"datetime": "2021-01-04", "open": "10", "high": "12",
                        "low": "9", "close": "11", "volume": "100"}]}
        self.sip = {"symbol": "ONDS", "bars": [{"t": "2021-01-04T05:00:00Z",
                    "o": 10, "h": 12, "l": 9, "c": 11, "v": 100}],
                    "next_page_token": None}

    def test_equal_observations(self):
        result = compare_observations(self.days, self.twelve, lambda _: self.sip, 1)
        self.assertEqual(result["sessions"], 1)
        self.assertEqual(result["price_fields_over_one_cent"], 0)

    def test_two_days_are_compared_in_calendar_order(self):
        days = (date(2021, 1, 4), date(2021, 1, 5))
        self.twelve["values"].insert(0, {"datetime": "2021-01-05", "open": "20",
            "high": "22", "low": "19", "close": "21", "volume": "200"})
        self.sip["bars"].append({"t": "2021-01-05T05:00:00Z",
            "o": 20, "h": 22, "l": 19, "c": 21, "v": 200})
        result = compare_observations(days, self.twelve, lambda _: self.sip, 1)
        self.assertEqual(result["fields"]["open"]["equal"], 2)

    def test_diagnostic_reports_delta_without_source_prices(self):
        self.sip["bars"][0]["c"] = 12
        result = compare_observations(self.days, self.twelve, lambda _: self.sip,
                                      1, diagnostic=True)
        self.assertEqual(result["summary"]["sessions"], 1)
        self.assertEqual(result["deviations"], [{"date": "2021-01-04",
            "field": "close", "sip_minus_twelve_usd": "1",
            "absolute_difference_usd": "1"}])

    def test_incomplete_sip_is_rejected(self):
        self.sip["bars"] = []
        with self.assertRaises(ValueError):
            compare_observations(self.days, self.twelve, lambda _: self.sip, 1)


if __name__ == "__main__":
    unittest.main()
