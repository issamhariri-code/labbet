"""Hand-calculated synthetic diagnosis; no market data or network."""
from copy import deepcopy
from datetime import date
from decimal import Decimal as D, localcontext
from fractions import Fraction
import json
import unittest
from review.msft_reference_diagnosis import POLICY, DEFINITION_KEYS, diagnose, interval, validate_design

class Diagnosis(unittest.TestCase):
    def setUp(self):
        self.days = (date(2021, 12, 10), date(2021, 12, 13))
        self.left = tuple((d, D("10"), D("12"), D("9"), D("11"), 100) for d in self.days)

    def run_diagnosis(self, right=None):
        return diagnose(self.days, self.days, (self.days[1],), self.left, right or self.left)

    def test_equal_has_complete_denominators_without_approval(self):
        r=self.run_diagnosis()
        self.assertEqual(r["diagnosis"]["histograms"], {"price_usd":{"zero":8}, "price_bps":{"zero":8}, "volume_percent":{"zero":2}})
        self.assertFalse(r["reference_ready"])
        self.assertFalse(r["decision_packet"]["automatic_followup_fetch"])

    def test_intervals_are_disjoint_at_every_boundary(self):
        for name in ("absolute_price_usd_edges", "relative_price_bps_edges", "relative_volume_percent_edges"):
            edges=POLICY[name]
            self.assertEqual(interval(Fraction(0),edges),"zero")
            for i,edge in enumerate(edges[1:],1):
                self.assertEqual(interval(Fraction(edge),edges),"gt_"+edges[i-1]+"_le_"+edge)
            self.assertEqual(interval(Fraction(edges[-1])+1,edges),"gt_"+edges[-1])

    def test_subcent_difference_is_not_rounded_away(self):
        right=list(self.left);right[0]=(self.days[0],D("10.00000000001"),D("12"),D("9"),D("11"),100)
        r=self.run_diagnosis(right)
        self.assertEqual(r["different_price_fields"],1)
        item=r["diagnosis"]["differing_or_undefined_fields"][0]
        self.assertEqual(item["intervals"]["price_usd"],"gt_0_le_0.000001")
        self.assertNotIn("10.00000000001",json.dumps(r))

    def test_large_price_and_volume_differences_remain_separate(self):
        right=list(self.left);right[0]=(self.days[0],D("10"),D("15"),D("9"),D("11"),200)
        r=self.run_diagnosis(right)
        self.assertEqual(r["diagnosis"]["histograms"]["price_usd"]["gt_1"],1)
        self.assertEqual(r["diagnosis"]["histograms"]["volume_percent"]["gt_25"],1)
        self.assertEqual(r["different_price_fields"],1)
        self.assertFalse(r["diagnosis"]["intervals_are_acceptance_thresholds"])

    def test_zero_volume_is_undefined_not_division_or_false_percent(self):
        self.left=tuple((*row[:5],0) for row in self.left)
        r=self.run_diagnosis()
        self.assertEqual(r["diagnosis"]["histograms"]["volume_percent"],{"undefined":2})
        self.assertEqual(len(r["diagnosis"]["differing_or_undefined_fields"]),2)

    def test_warmup_and_ex_day_populations_are_not_mixed(self):
        r=self.run_diagnosis()["diagnosis"]["populations"]
        for key in ("warmup","evaluation","ex_date","other_date"):
            self.assertEqual(r[key]["price_fields"],4)
            self.assertEqual(r[key]["volume_fields"],1)

    def test_fraction_classification_ignores_decimal_context(self):
        with localcontext() as context:
            context.prec=3
            self.assertEqual(interval(Fraction(D("0.010000000000000000001")),POLICY["absolute_price_usd_edges"]),"gt_0.01_le_0.1")

    def test_policy_definitions_and_prior_receipt_are_validated(self):
        definitions=dict(version="ref01-msft-definitions-v1",instrument="XNAS:MSFT",sources={s:{k:dict(status="unknown",statement="unknown",evidence="fixture") for k in DEFINITION_KEYS} for s in ("twelve","sip")})
        prior=dict(symbol="MSFT",status="compared",sip_requests=2,sip_hashes=["a","b"],result=dict(control_dates=50,price_fields=200,equal_price_fields=72,different_price_fields=128))
        validate_design(POLICY,definitions,prior)
        changed=deepcopy(POLICY);changed["absolute_price_usd_edges"]=["0","1"]
        with self.assertRaises(ValueError):validate_design(changed,definitions,prior)
        definitions["sources"]["sip"]["raw_basis"]["status"]="verified"
        with self.assertRaises(ValueError):validate_design(POLICY,definitions,prior)

    def test_partial_series_cannot_emit_a_decision_packet(self):
        with self.assertRaises(ValueError):self.run_diagnosis(self.left[:1])

    def test_more_than_32_differences_are_not_truncated(self):
        days=tuple(date(2021,1,d) for d in range(1,11))
        left=tuple((d,D("10"),D("12"),D("9"),D("11"),100) for d in days)
        right=tuple((d,D("20"),D("22"),D("19"),D("21"),200) for d in days)
        r=diagnose(days,days,(),left,right)
        self.assertEqual(r["different_price_fields"],40)
        self.assertEqual(len(r["diagnosis"]["differing_or_undefined_fields"]),50)
