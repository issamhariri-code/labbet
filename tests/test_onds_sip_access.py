"""Synthetic access gate tests."""
from datetime import date
import unittest
from review.onds_sip_access import require_access

class AccessTests(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 12, 21)
        self.review = dict(approved=True, reviewed_on="2026-12-21",
            valid_until="2026-12-21", account="alpaca-paper-personal",
            purpose="private-memory-comparison", identity_reference="synthetic identity",
            rights_reference="synthetic rights", quota_reference="synthetic quota",
            sip_max_requests=2, out_of_pocket_usd=0)
    def test_explicit_gate(self):
        self.assertEqual(require_access(self.review, self.day), 2)
    def test_closed_without_review(self):
        for field, value in (("approved", False), ("reviewed_on", "2026-12-20"),
                             ("rights_reference", ""), ("sip_max_requests", 4),
                             ("out_of_pocket_usd", 1)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                require_access(dict(self.review, **{field:value}), self.day)
