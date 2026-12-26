"""Synthetic harness checks, not a replay of actual trading decisions."""
from datetime import date, timedelta
from decimal import Decimal as D
from fractions import Fraction
import unittest
from review.onds_sip_sensitivity import scenario, run_sensitivity

HASH = "a" * 64


def part(metrics=None):
    return {"status": "tested" if metrics is not None else "not_tested",
            "reason": "" if metrics is not None else "missing real context",
            "metrics": metrics or {}}


class SensitivityTests(unittest.TestCase):
    def setUp(self):
        self.days = tuple(date(2021, 1, 4) + timedelta(days=n) for n in range(8))
        self.rows = tuple((d, D("10"), D("12"), D("9"), D("11"), 100) for d in self.days)
        self.findings = [{"date": d.isoformat(), "field": "open",
            "sip_minus_twelve_usd": "0.02", "absolute_difference_usd": "0.02"}
            for d in self.days]

    def run_case(self, replay):
        return run_sensitivity(self.days, self.rows, self.findings, replay,
            expected_rules_sha256=HASH, observed_rules_sha256=HASH)

    def test_only_selected_field_changes_and_input_is_preserved(self):
        changed = scenario(self.days, self.rows, self.findings[:1])
        self.assertEqual(changed[0][1], D("10.02"))
        self.assertEqual(changed[0][2:], self.rows[0][2:])
        self.assertEqual(changed[1:], self.rows[1:])
        self.assertEqual(self.rows[0][1], D("10"))

    def test_open_can_change_calibration_without_changing_signal(self):
        def replay(rows):
            return {"signals": part({"candidate": True}),
                "calibration": part({"return": sum(
                    (Fraction(r[4]) - Fraction(r[1])) / Fraction(r[1]) for r in rows)}),
                "decisions": part()}
        result = self.run_case(replay)
        parts = result["cases"][0]["parts"]
        self.assertEqual(parts["signals"]["status"], "unchanged")
        self.assertEqual(parts["calibration"]["status"], "affected")
        self.assertEqual(parts["decisions"]["status"], "not_tested")
        self.assertEqual(len(result["cases"]), 9)
        self.assertFalse(result["paper_readiness_assessed"])

    def test_missing_decisions_never_mean_no_effect(self):
        replay = lambda rows: {"signals": part({"candidate": False}),
                              "calibration": part(), "decisions": part()}
        self.assertEqual(self.run_case(replay)["status"], "not_tested")

    def test_decision_threshold_crossing_is_reported(self):
        def replay(rows):
            return {"signals": part({"candidate": True}), "calibration": part({"fixed": 1}),
                    "decisions": part({"filled": rows[0][1] <= D("10.01")})}
        report = self.run_case(replay)
        self.assertEqual(report["cases"][0]["parts"]["decisions"]["changed"],
                         [{"metric": "filled"}])

    def test_invalid_hybrid_and_duplicate_targets_are_rejected(self):
        invalid = dict(self.findings[0], sip_minus_twelve_usd="3", absolute_difference_usd="3")
        with self.assertRaises(ValueError):
            scenario(self.days, self.rows, [invalid])
        with self.assertRaises(ValueError):
            scenario(self.days, self.rows, [self.findings[0], self.findings[0]])

    def test_changed_rules_and_empty_test_are_rejected(self):
        with self.assertRaises(ValueError):
            run_sensitivity(self.days, self.rows, self.findings, lambda _: {},
                expected_rules_sha256=HASH, observed_rules_sha256="b" * 64)
        with self.assertRaises(ValueError):
            self.run_case(lambda _: {p: part({}) for p in ("signals","calibration","decisions")})
