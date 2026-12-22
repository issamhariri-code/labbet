"""Synthetic price-only sensitivity and locked-rule boundary checks."""
from datetime import date,timedelta
from decimal import Decimal as D
import unittest
from fractions import Fraction
from review.onds_sip_price_probe import price_probe, change_summary
from run_onds_price_probe import parse_rows


class PriceProbeTests(unittest.TestCase):
    def setUp(self):
        self.days=tuple(date(2021,1,1)+timedelta(days=n) for n in range(261))
        self.rows=tuple((d,D("10"),D("12"),D("9"),D("11"),100) for d in self.days)
        self.findings=[{"date":d.isoformat(),"field":"open",
            "sip_minus_twelve_usd":"0.02","absolute_difference_usd":"0.02"}
            for d in self.days[:8]]

    def test_open_changes_returns_without_price_rule_changes(self):
        result=price_probe(self.days,self.rows,self.findings)
        self.assertEqual(len(result["cases"]),9)
        self.assertEqual(result["planned_decision_days"],8)
        joint=result["cases"][0]
        self.assertEqual(joint["price_rules"]["status"],"unchanged")
        self.assertEqual(len(joint["daily_return_inputs"]["changed"]),8)
        self.assertTrue(all(x["period"]=="warmup" for x in joint["daily_return_inputs"]["changed"]))
        self.assertEqual(result["trading_decisions"],"not_tested")
        self.assertFalse(result["paper_readiness_assessed"])

    def test_warmup_high_can_change_first_evaluation_day(self):
        rows=list(self.rows)
        rows[252]=(self.days[252],D("10"),D("12"),D("9"),D("11.8"),250)
        findings=[dict(f,field="high",sip_minus_twelve_usd="0.1",
                       absolute_difference_usd="0.1") for f in self.findings]
        result=price_probe(self.days,tuple(rows),findings)
        changed=result["cases"][0]["price_rules"]["changed"]
        self.assertIn({"decision_date":self.days[253].isoformat(),"rule":"H3",
                       "before":True,"after":False},changed)
        self.assertEqual(result["cases"][0]["daily_return_inputs"]["status"],"unchanged")

    def test_close_changes_only_after_observation(self):
        findings=list(self.findings)
        findings[-1]=dict(findings[-1],date=self.days[255].isoformat(),field="close",
                          sip_minus_twelve_usd="0.025",absolute_difference_usd="0.025")
        result=price_probe(self.days,self.rows,findings)
        changed=result["cases"][0]["price_rules"]["changed"]
        self.assertTrue(changed)
        self.assertTrue(all(x["decision_date"]>self.days[255].isoformat() for x in changed))
        self.assertTrue(any(x["rule"]=="return20" for x in changed))

    def test_incomplete_input_and_bad_field_stop(self):
        with self.assertRaises(ValueError):
            price_probe(self.days,self.rows[:-1],self.findings)
        bad=list(self.findings)
        bad[0]=dict(bad[0],field="volume")
        with self.assertRaises(ValueError):
            price_probe(self.days,self.rows,bad)

    def test_twelve_parser_returns_ascending_exact_rows(self):
        day=self.days[0]
        doc={"status":"ok","meta":{"symbol":"ONDS","interval":"1day","currency":"USD",
             "exchange_timezone":"America/New_York","exchange":"NASDAQ","mic_code":"XNCM",
             "type":"Common Stock"},"values":[{"datetime":str(day),"open":"10",
             "high":"12","low":"9","close":"11.025","volume":"100"}]}
        rows=parse_rows(doc,(day,))
        self.assertEqual(rows[0][4],D("11.025"))

    def test_tiny_exact_change_is_reported_without_reconstructable_ratio(self):
        result=change_summary(Fraction(1,10**12))
        self.assertEqual(result,{"direction":"higher","absolute_change_band":"at_most_1bp"})
        self.assertNotIn("delta",result)
