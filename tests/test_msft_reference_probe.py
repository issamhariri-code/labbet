"""Synthetic hand-checkable values. No provider data or live calls."""
from copy import deepcopy
from datetime import date
import json
import unittest

from api_contracts import ApiFailure
from review.msft_reference_probe import assess


SESSIONS = (date(2021, 1, 4), date(2021, 1, 5), date(2021, 1, 6))


def document():
    return {"status": "ok", "meta": {"symbol": "MSFT", "interval": "1day", "currency": "USD",
        "exchange_timezone": "America/New_York", "exchange": "NASDAQ", "mic_code": "XNGS",
        "type": "Common Stock"}, "values": [{"datetime": d.isoformat(), "open": "10.12345678901",
        "high": "12", "low": "9", "close": "11", "volume": "100"} for d in reversed(SESSIONS)]}


class ReferenceValidation(unittest.TestCase):
    def test_exact_counts_and_no_raw_values(self):
        result = assess(document(), SESSIONS, 1)
        self.assertEqual((result["validated"], result["price_fields_validated"],
                          result["warmup_sessions"], result["evaluation_sessions"]), (3, 12, 1, 2))
        self.assertFalse(result["reference_ready"])
        self.assertNotIn("10.12345678901", json.dumps(result))
        self.assertEqual(result["quality"]["corporate_action_completeness"], "not_tested")

    def test_wrong_metadata(self):
        for key, value in (("symbol", "ONDS"), ("currency", "SEK"), ("mic_code", "XNCM"),
                           ("exchange_timezone", "UTC"), ("type", "ETF"), ("interval", "1min")):
            with self.subTest(key=key):
                doc = document(); doc["meta"][key] = value
                with self.assertRaises(ApiFailure): assess(doc, SESSIONS, 1)

    def test_missing_extra_duplicate_and_unordered_dates(self):
        original = document()
        variants = [original["values"][:-1], original["values"] + [original["values"][0]],
                    [original["values"][0]] * 3, list(reversed(original["values"]))]
        for values in variants:
            with self.subTest(values=values):
                doc = document(); doc["values"] = values
                with self.assertRaises(ApiFailure): assess(doc, SESSIONS, 1)

    def test_invalid_prices_volume_and_ohlc(self):
        for field, value in (("open", "NaN"), ("open", "0"), ("open", "13"),
                             ("open", "10.123456789012"), ("low", "14"),
                             ("volume", "-1"), ("volume", "1.5")):
            with self.subTest(field=field, value=value):
                doc = document(); doc["values"][0][field] = value
                with self.assertRaises(ApiFailure): assess(doc, SESSIONS, 1)

    def test_zero_activity_is_valid_ohlcv_but_requires_review(self):
        doc = document()
        doc["values"][-1].update(open="10", high="10", low="10", close="10", volume="0")
        result = assess(doc, SESSIONS, 1)
        self.assertEqual(result["activity"]["warmup"], dict(sessions=1, zero_volume=1, zero_range=1))
        self.assertEqual(result["activity"]["evaluation"]["zero_volume"], 0)
        self.assertEqual(result["activity_status"], "review_required")
        self.assertFalse(result["reference_ready"])

    def test_contradictory_adjustment(self):
        for section in ("meta", None):
            doc = document(); target = doc if section is None else doc[section]
            target["adjust"] = "splits"
            with self.assertRaises(ApiFailure): assess(doc, SESSIONS, 1)

    def test_http_success_with_provider_error(self):
        with self.assertRaises(ApiFailure): assess({"status": "error", "code": 429}, SESSIONS, 1)

    def test_design_errors(self):
        for days, warmup in ((SESSIONS, True), (SESSIONS, 3), (SESSIONS, -1),
                              ((), 0), (tuple(reversed(SESSIONS)), 1)):
            with self.subTest(days=days, warmup=warmup):
                with self.assertRaises(ApiFailure): assess(document(), days, warmup)


if __name__ == "__main__":
    unittest.main()
