"""Hand-checkable, fictional MSFT bars. No live sources or credentials."""
from copy import deepcopy
from datetime import date
from decimal import Decimal as D
import json
import unittest

from review.msft_reference_final_check import compare_controls, parse_twelve, read_sip_pages
from review.onds_sip_pages import decode_page
from api_contracts import ApiFailure

DAYS = (date(2021, 1, 4), date(2021, 1, 5), date(2021, 1, 6))


def rows():
    return tuple((d, D("10"), D("12"), D("9"), D("11"), 100) for d in DAYS)


def bar(day):
    return dict(t=day.isoformat() + "T05:00:00Z", o=10, h=12, l=9, c=11, v=100)


def document():
    return dict(status="ok", meta=dict(symbol="MSFT", interval="1day", currency="USD",
        exchange_timezone="America/New_York", exchange="NASDAQ", mic_code="XNGS", type="Common Stock"),
        values=[dict(datetime=d.isoformat(), open="10", high="12", low="9", close="11", volume="100") for d in reversed(DAYS)])


class ExactControls(unittest.TestCase):
    def test_exact_counts_and_no_automatic_approval(self):
        result = compare_controls(DAYS, (DAYS[0], DAYS[2]), (DAYS[2],), rows(), rows())
        self.assertEqual((result["control_dates"], result["equal_price_fields"], result["different_price_fields"]), (2, 8, 0))
        self.assertFalse(result["reference_ready"])
        self.assertEqual(result["differing_fields"], [])

    def test_subcent_difference_is_flagged_without_values(self):
        right = list(rows()); row = list(right[2]); row[4] += D("0.00000000001"); right[2] = tuple(row)
        result = compare_controls(DAYS, (DAYS[2],), (DAYS[2],), rows(), right)
        self.assertEqual(result["different_price_fields"], 1)
        self.assertEqual(result["differing_fields"], [dict(date="2021-01-06", field="close", sip_relative_to_twelve="higher", ex_date=True)])
        self.assertNotIn("11.00000000001", json.dumps(result))

    def test_volume_difference_does_not_change_price_assessment(self):
        right = list(rows()); right[1] = (*right[1][:5], 101)
        result = compare_controls(DAYS, (DAYS[1],), (), rows(), right)
        self.assertEqual(result["different_price_fields"], 0)
        self.assertEqual(result["fields"]["volume"]["different"], 1)
        self.assertEqual(result["price_assessment"], "equal_on_control_dates")

    def test_unselected_prices_do_not_enter_comparison(self):
        right = list(rows()); right[1] = (DAYS[1], D("11"), D("12"), D("9"), D("10"), 100)
        result = compare_controls(DAYS, (DAYS[0], DAYS[2]), (), rows(), right)
        self.assertEqual(result["different_price_fields"], 0)

    def test_partial_or_misaligned_sources_never_count_as_equal(self):
        for right in (rows()[:-1], tuple(reversed(rows())), (rows()[0], rows()[0], rows()[2])):
            with self.subTest(right=right):
                with self.assertRaises(ValueError): compare_controls(DAYS, (DAYS[0],), (), rows(), right)

    def test_invalid_prices_ohlc_and_volume(self):
        for index, value in ((1, D("NaN")), (1, D("0")), (1, 10.0), (1, D("13")), (5, -1), (5, True)):
            right = list(rows()); changed = list(right[0]); changed[index] = value; right[0] = tuple(changed)
            with self.subTest(index=index, value=value):
                with self.assertRaises(ValueError): compare_controls(DAYS, (DAYS[0],), (), rows(), right)

    def test_zero_activity_retains_denominator(self):
        right = list(rows()); right[0] = (DAYS[0], D("10"), D("10"), D("10"), D("10"), 0)
        result = compare_controls(DAYS, (DAYS[0],), (), rows(), right)
        self.assertEqual(result["control_dates"], 1)
        self.assertEqual(len(result["activity_flags"]), 1)

    def test_two_pages_and_exact_decimal_decode(self):
        pages = {None: dict(symbol="MSFT", bars=[bar(DAYS[0])], next_page_token="next"),
                 "next": dict(symbol="MSFT", bars=[bar(DAYS[1]), bar(DAYS[2])], next_page_token=None)}
        self.assertEqual(len(read_sip_pages(pages.__getitem__, DAYS)), 3)
        self.assertEqual(decode_page(b'{"p":10.12345678901}')["p"], D("10.12345678901"))

    def test_wrong_symbol_timezone_and_page_cycle(self):
        wrong = dict(symbol="ONDS", bars=[], next_page_token=None)
        with self.assertRaises(ValueError): read_sip_pages(lambda _: wrong, DAYS)
        item = bar(DAYS[0]); item["t"] = "2021-01-04T00:00:00"
        with self.assertRaises(ValueError): read_sip_pages(lambda _: dict(symbol="MSFT", bars=[item], next_page_token=None), DAYS[:1])
        with self.assertRaises(ValueError): read_sip_pages(lambda _: dict(symbol="MSFT", bars=[], next_page_token="cycle"), DAYS)

    def test_page_limit_and_missing_final_page(self):
        for limit in (True, 0, 3):
            with self.assertRaises(ValueError): read_sip_pages(lambda _: None, DAYS, limit)
        with self.assertRaises(ValueError): read_sip_pages(lambda _: dict(symbol="MSFT", bars=[], next_page_token="more"), DAYS, 1)

    def test_twelve_identity_and_price_basis(self):
        self.assertEqual(parse_twelve(document(), DAYS), rows())
        for key, value in (("symbol", "ONDS"), ("currency", "SEK"), ("adjust", "splits")):
            doc = document(); doc["meta"][key] = value
            with self.subTest(key=key):
                with self.assertRaises(ApiFailure): parse_twelve(doc, DAYS)

    def test_duplicate_json_and_control_selection(self):
        with self.assertRaises(ValueError): decode_page(b'{"x":1,"x":2}')
        for selected, events in (((), ()), ((DAYS[0], DAYS[0]), ()), ((DAYS[0],), (DAYS[2],))):
            with self.assertRaises(ValueError): compare_controls(DAYS, selected, events, rows(), rows())


if __name__ == "__main__":
    unittest.main()
