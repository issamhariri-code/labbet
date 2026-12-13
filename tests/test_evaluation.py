from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from unittest import TestCase

from review.evaluation import (
    DAILY_REQUIREMENTS, Eligibility, Event, Outcome, Status, compare_reports, daily_coverage,
    freeze_frame, history_horizon, history_inventory, make_report,
)


NOW = datetime(2026, 12, 11, 17, tzinfo=timezone.utc)
MEMBERS = frozenset({"AAPL", "ONDS", "DELIST", "CLOSED"})
SCHEDULED = frozenset({"AAPL", "ONDS", "DELIST", "OUTSIDE"})


def frozen(**options):
    policy = dict(calendar_version="xnas-fixture-v1", cost_version="fee-v1", min_paired_bps=10_000)
    policy.update(options)
    return freeze_frame((Eligibility(NOW, NOW - timedelta(seconds=1), "universe-prev",
                                      MEMBERS, SCHEDULED),), **policy)


READY = Event(Status.DATA_READY, "archive-row-v1", "fixture-source-v1", "raw")
SIGNAL = Event(Status.SIGNAL, "rule-1")
APPROVE = Event(Status.RISK_APPROVED, "risk-1")
FILL = Event(Status.FILLED, "fill-1")
NO_SIGNAL = Event(Status.NO_SIGNAL, "no-signal-1")


class DailyCoverageTests(TestCase):
    def setUp(self):
        self.days = tuple(NOW.date() - timedelta(days=i) for i in range(700, -1, -1))

    def test_seed_thresholds_bound_only_the_accumulator(self):
        for item in DAILY_REQUIREMENTS:
            if item.name.startswith("EMA"):
                numerator, denominator = item.minimum - 1, item.minimum + 1
            elif item.name in ("RSI14", "ATR14"):
                numerator, denominator = 13, 14
            else:
                self.assertEqual(item.minimum, item.target)
                continue
            updates = item.target - item.minimum
            self.assertLessEqual(100 * numerator**updates, denominator**updates)
            self.assertGreater(100 * numerator**(updates-1), denominator**(updates-1))

    def test_all_boundaries_and_same_day_exclusion(self):
        for requirement in DAILY_REQUIREMENTS:
            for n in (requirement.minimum - 1, requirement.minimum, requirement.target - 1, requirement.target):
                result = history_inventory(self.days, self.days[-1], self.days[-n-1:])[requirement.name]
                self.assertEqual(result["minimum_met"], n >= requirement.minimum)
                self.assertEqual(result["window_complete"], n >= requirement.target)
                self.assertEqual(result["deficit"], requirement.target - n)

    def test_later_days_and_revisions_cannot_fill_an_internal_gap(self):
        at = self.days[-4]
        available = self.days[:100] + self.days[-35:-6] + self.days[-5:] * 3
        result = daily_coverage(self.days, at, available, 21)
        self.assertEqual((result.missing_sessions, result.consecutive, result.deficit),
                         ((self.days[-6],), 1, 1))

    def test_short_calendar_is_not_a_complete_archive(self):
        result = daily_coverage(self.days[-22:], self.days[-1], self.days, 253)
        self.assertEqual((result.calendar_shortfall, result.missing_sessions, result.deficit), (232, (), 232))
        for bad in (self.days[:-1], self.days[::-1], self.days + self.days[-1:]):
            with self.assertRaises(ValueError):
                daily_coverage(bad, self.days[-1], self.days, 21)

    def test_138_session_snapshot_has_different_deficits_by_requirement(self):
        report = history_inventory(self.days, self.days[-1], self.days[-139:-1])
        self.assertEqual({name: row["deficit"] for name,row in report.items() if row["deficit"]},
                         {"EMA50":28,"EMA200":523,"SMA200":62,"prior_high252":115})


class HorizonTests(TestCase):
    def setUp(self):
        exceptions = {str(year): "" for year in range(2018, 2025)}
        self.spec = dict(version="fixture-v1", purpose="coverage_only", trade="X:X",
                         market="M:A", size_reference="M:B", basis="raw", currency="USD",
                         timezone="America/New_York", years=5, prior_sessions=253,
                         calendar_from="2018-01-01", through="2024-02-29", closed=exceptions,
                         early_close=dict(exceptions, **{"2023": "1124"}))

    def load(self):
        raw = json.dumps(self.spec).encode()
        return history_horizon(raw, sha256(raw).hexdigest())

    def test_calendar_years_warmup_dst_and_early_close(self):
        plan = self.load()
        self.assertEqual(plan.evaluation_days[0].isoformat(), "2019-03-01")
        self.assertEqual(plan.evaluation_days[-1].isoformat(), "2024-02-29")
        self.assertEqual(len(plan.sessions)-len(plan.evaluation_days), 253)
        self.assertEqual(plan.window(plan.evaluation_days[0],253), plan.sessions[:253])
        for day, hour in (("2023-11-24",18), ("2023-07-14",20), ("2023-12-01",21)):
            self.assertEqual(plan.closes[plan.sessions.index(date.fromisoformat(day))].hour, hour)

    def test_unpaired_dates_revisions_and_absent_reference(self):
        plan = self.load()
        a,b,c = plan.instruments
        rows = {a:plan.sessions, b:plan.sessions[1:] + plan.sessions[-1:]}
        result = plan.inventory(rows)
        self.assertFalse(result["calendar_complete"])
        self.assertEqual(result["paired_dates"],0)
        self.assertEqual(result["series"][b]["missing_warmup"],1)
        self.assertEqual(result["series"][c]["present"],0)
        self.assertTrue(plan.inventory(dict.fromkeys(plan.instruments,plan.sessions))["calendar_complete"])

    def test_invalid_frozen_design_rejected(self):
        with self.assertRaisesRegex(ValueError,"changed"):
            history_horizon(b"{}", "0"*64)
        for key, value in (("years",4),("market","X:X"),("prior_sessions",252),
                           ("closed",{}),("closed",self.spec["early_close"])):
            with self.subTest(key=key):
                original = self.spec[key]
                self.spec[key] = value
                with self.assertRaises(ValueError):
                    self.load()
                self.spec[key] = original


class EvaluationTests(TestCase):
    def setUp(self):
        self.frame = frozen()
        self.slots = {slot.instrument: slot for slot in self.frame.opportunities}

    def report(self, outcomes, frame=None):
        return make_report(self.frame if frame is None else frame,
                           strategy_version="strategy-v1", outcomes=tuple(outcomes))

    def test_removed_price_row_keeps_denominator_and_flags_open_position(self):
        self.assertEqual(set(self.slots), {"AAPL", "DELIST", "ONDS"})
        aapl = Outcome(self.slots["AAPL"], False, (READY, NO_SIGNAL))
        delisted = Outcome(self.slots["DELIST"], True, (READY, Event(Status.UNRESOLVED, "delisting-settlement-unknown")))
        onds = Outcome(self.slots["ONDS"], True, (READY, SIGNAL, APPROVE, FILL,
                       Event(Status.VALUED, "valuation-ok", pnl_minor=300)))
        original = self.report((aapl, delisted, onds))
        gap = Outcome(self.slots["ONDS"], True, (Event(Status.DATA_GAP, "missing-bar"),))
        failed = self.report((gap, delisted, aapl))
        result = compare_reports(failed, original)
        self.assertEqual((result.denominator, result.paired_resolved, result.status),
                         (3, 1, "insufficient_evidence"))
        self.assertEqual((original.counts["data_gap"], failed.counts["data_gap"]), (0, 1))
        self.assertTrue(gap.valuation_uncertain)
        self.assertTrue(delisted.valuation_uncertain)
        self.assertIsNone(gap.events[-1].pnl_minor)

    def test_no_signal_risk_rejection_and_unfilled_each_keep_their_own_status(self):
        items = (Outcome(self.slots["AAPL"], False, (READY, NO_SIGNAL)),
                 Outcome(self.slots["DELIST"], False, (READY, SIGNAL, Event(Status.RISK_REJECTED, "limit"))),
                 Outcome(self.slots["ONDS"], False, (READY, SIGNAL, APPROVE, Event(Status.UNFILLED, "expired"))))
        report = self.report(items)
        result = compare_reports(report, report)
        self.assertEqual((result.denominator, result.paired_resolved, result.status), (3, 3, "coverage_met"))
        self.assertEqual([report.counts[key] for key in ("no_signal", "risk_rejected", "unfilled")], [1,1,1])

    def test_wrong_frame_cost_or_source_evidence_is_rejected(self):
        base = tuple(Outcome(slot, False, (READY, NO_SIGNAL)) for slot in self.frame.opportunities)
        with self.assertRaisesRegex(ValueError, "same frozen"):
            compare_reports(self.report(base), self.report(base, frozen(cost_version="fee-v2")))
        revised = replace(base[0], events=(replace(READY, reference="changed-archive-row"), NO_SIGNAL))
        with self.assertRaisesRegex(ValueError, "same data evidence"):
            compare_reports(self.report(base), self.report((revised, *base[1:])))

    def test_duplicate_missing_and_impossible_outcomes_do_not_pass(self):
        base = tuple(Outcome(slot, False, (READY, NO_SIGNAL)) for slot in self.frame.opportunities)
        for incomplete in (base[:-1], (*base, base[0])):
            with self.assertRaisesRegex(ValueError, "exactly one"):
                self.report(incomplete)
        with self.assertRaisesRegex(ValueError, "transition"):
            Outcome(self.slots["AAPL"], False, (READY, Event(Status.UNFILLED, "no order")))
        with self.assertRaisesRegex(ValueError, "visible"):
            Eligibility(NOW, NOW + timedelta(seconds=1), "future", MEMBERS, SCHEDULED)
