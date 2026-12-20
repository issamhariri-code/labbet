from decimal import Decimal
from itertools import combinations
from unittest import TestCase

from review.entry_placebo import DRAWS, entry_placebo


class PlaceboTests(TestCase):
    def test_equal_frequency_hand_enumeration_with_negative_and_positive_outcomes(self):
        nets = tuple(map(Decimal, ("-2", "1", "3", "7")))
        result = entry_placebo(nets, (True, False, False, True))
        possibilities = sorted(sum(p) for p in combinations(nets, 2))
        self.assertEqual(possibilities, [-1, 1, 4, 5, 8, 10])
        self.assertEqual(Decimal(result["uniform_expected_total_usd"]), sum(possibilities) / 6)
        self.assertEqual(result["buy_days"], 3)
        self.assertEqual(result["candidate_total_usd"], "5")
        self.assertEqual(Decimal(result["candidate_minus_expected_usd"]), Decimal("0.5"))
        self.assertEqual(sum(result["control_counts"].values()), DRAWS)
        self.assertEqual(result["quantiles_total_usd"]["5"], "-1")
        self.assertEqual(result["quantiles_total_usd"]["95"], "10")
        self.assertTrue(all(result["control_counts"].values()))
        self.assertEqual(result, entry_placebo(nets, (True, False, False, True)))

    def test_all_or_no_buys_and_equal_payoffs_have_only_ties(self):
        nets = tuple(map(Decimal, ("0.005", "0.005", "0.005")))
        for signals, expected in (((False,) * 3, "0"), ((True,) * 3, "0.015"), ((True, False, True), "0.01")):
            with self.subTest(signals=signals):
                result = entry_placebo(nets, signals)
                self.assertEqual(result["control_counts"], dict(below=0, equal=DRAWS, above=0))
                self.assertEqual(result["candidate_total_usd"], expected)

    def test_missing_data_keeps_calendar_and_inhibits_placebo_comparison(self):
        for nets, signals in (((Decimal(1), None), (True, False)), ((Decimal(1), Decimal(2)), (True, None))):
            result = entry_placebo(nets, signals)
            self.assertEqual((result["status"], result["planned_decisions"], result["completed_draws"]),
                             ("insufficient_evidence", 2, 0))

    def test_invalid_or_unpaired_inputs_are_rejected(self):
        for nets, flags in (((), ()), ((Decimal(2),), (True, False)), ((Decimal("NaN"),), (True,)),
                            ((1.0,), (True,)), ((Decimal(3),), (1,))):
            with self.assertRaises(ValueError):
                entry_placebo(nets, flags)
