"""Synthetic diagnosis; neither saved source prices nor network access."""
from datetime import date
from decimal import Decimal as D
from hashlib import sha256
import json
import unittest
from review.onds_sip_diagnostic import bind_baseline, diagnose


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.days = (date(2021, 1, 4),)
        self.left = [(self.days[0], D("10"), D("12"), D("9"), D("11"), 100)]

    def test_strict_cent_boundary_and_signed_exact_deltas(self):
        right = [(self.days[0], D("10.01"), D("12"), D("8.98"), D("11.010000000001"), 200)]
        result = diagnose(self.days, self.left, right)
        self.assertEqual(result["deviations"], [
            {"date": "2021-01-04", "field": "low", "sip_minus_twelve_usd": "-0.02",
             "absolute_difference_usd": "0.02"},
            {"date": "2021-01-04", "field": "close", "sip_minus_twelve_usd": "0.010000000001",
             "absolute_difference_usd": "0.010000000001"}])
        self.assertFalse(result["expected_count_matches"])

    def test_equal_observations_have_no_findings(self):
        self.assertEqual(diagnose(self.days, self.left, self.left)["deviations"], [])

    def test_baseline_digest_is_required(self):
        doc = {"status": "observed", "result": {"sessions": 1507,
            "price_fields_over_one_cent": 8}, "sip_requests": 2, "sip_hashes": ["a", "b"]}
        raw = json.dumps(doc).encode()
        self.assertEqual(bind_baseline(raw, sha256(raw).hexdigest()), doc)
        with self.assertRaises(ValueError):
            bind_baseline(raw + b" ", sha256(raw).hexdigest())

    def test_excess_findings_do_not_produce_a_partial_list(self):
        from datetime import timedelta
        days = tuple(self.days[0] + timedelta(days=n) for n in range(9))
        left = [(d, D("10"), D("12"), D("9"), D("11"), 100) for d in days]
        right = [(d, D("20"), D("22"), D("19"), D("21"), 100) for d in days]
        result = diagnose(days, left, right)
        self.assertEqual(result["status"], "diagnostic_limit_exceeded")
        self.assertEqual(result["summary"]["price_fields_over_one_cent"], 36)
        self.assertEqual(result["deviations"], [])
