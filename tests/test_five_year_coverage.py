"""Synthetic tests for the five-year date inventory."""
from datetime import date
import unittest

from api_contracts import ApiFailure
from five_year_coverage import assess
from run_five_year_coverage import request_parameters

DAYS = (date(2021, 1, 4), date(2021, 1, 5), date(2021, 1, 6))


def response(dates):
    return {"status": "ok", "meta": {"symbol": "ONDS", "interval": "1day",
            "currency": "USD", "exchange_timezone": "America/New_York",
            "exchange": "NASDAQ", "mic_code": "XNCM", "type": "Common Stock"},
            "values": [{"datetime": day} for day in dates]}


class CoverageTests(unittest.TestCase):
    def test_request_binds_time_period_and_raw_basis(self):
        params = request_parameters("ONDS")
        self.assertEqual(params["start_date"], "2020-12-10")
        self.assertEqual(params["end_date"], "2026-12-10T23:59:59")
        self.assertEqual(params["outputsize"], "1507")
        self.assertEqual(params["adjust"], "none")
        self.assertEqual(params["mic_code"], "XNCM")
        self.assertEqual(request_parameters("SPY")["mic_code"], "ARCX")
        with self.assertRaises(KeyError):
            request_parameters("UNREVIEWED")

    def test_complete_dates(self):
        result = assess(response(["2021-01-06", "2021-01-05", "2021-01-04"]), "ONDS", DAYS)
        self.assertTrue(result["complete"])
        self.assertEqual(result["present"], 3)
        self.assertEqual(result["missing"], [])

    def test_missing_date_is_reported(self):
        result = assess(response(["2021-01-06", "2021-01-04"]), "ONDS", DAYS)
        self.assertFalse(result["complete"])
        self.assertEqual(result["missing"], ["2021-01-05"])

    def test_duplicate_and_outside_dates_are_rejected(self):
        for dates in (["2021-01-06", "2021-01-06"], ["2021-01-07", "2021-01-04"]):
            with self.subTest(dates=dates), self.assertRaises(ApiFailure):
                assess(response(dates), "ONDS", DAYS)

    def test_metadata_and_basis_are_not_assumed(self):
        doc = response(["2021-01-06"])
        doc["meta"]["mic_code"] = "XNGS"
        with self.assertRaises(ApiFailure):
            assess(doc, "ONDS", DAYS)
        doc = response(["2021-01-06"])
        doc["adjust"] = "splits"
        with self.assertRaises(ApiFailure):
            assess(doc, "ONDS", DAYS)

    def test_provider_error_is_not_treated_as_missing_data(self):
        with self.assertRaises(ApiFailure):
            assess({"status": "error", "code": 429}, "ONDS", DAYS)


if __name__ == "__main__":
    unittest.main()
