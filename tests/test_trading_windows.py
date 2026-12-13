from datetime import date, datetime, time, timedelta
from unittest import TestCase
from zoneinfo import ZoneInfo

from execution.trading_windows import (
    Auction, HoldingClass, OrderType, TradingCalendar, TradingSession,
    earliest_entry, planned_exit_window, record_exit, record_protective_exit,
)


ZONE = ZoneInfo("America/New_York")
DAYS = """2026-11-27 2026-11-30 2026-12-01 2026-12-02 2026-12-03 2026-12-04
2026-12-07 2026-12-08 2026-12-09 2026-12-10 2026-12-11 2026-12-14 2026-12-15
2026-12-16 2026-12-17 2026-12-18 2026-12-21 2026-12-22 2026-12-23 2026-12-24
2026-12-28 2026-12-29 2026-12-30 2026-12-31 2027-01-04 2027-01-05 2027-01-06
2027-01-07 2027-01-08 2027-01-11 2027-01-12""".split()


def at(day, hour, minute=0):
    return datetime.combine(date.fromisoformat(day), time(hour, minute), ZONE)


def calendar():
    sessions = []
    for day in DAYS:
        close = 13 if day in {"2026-11-27", "2026-12-24"} else 16
        sessions.append(TradingSession(date.fromisoformat(day),
            Auction(at(day, 8), at(day, 9, 28), at(day, 9, 30)),
            Auction(at(day, 9, 30), at(day, close - 1, 55), at(day, close))))
    return TradingCalendar("synthetic-xnas-auction-v1", tuple(sessions))


def entry(order, done):
    return earliest_entry(calendar(), order, input_visible_at=done - timedelta(minutes=2),
                          strategy_ready_at=done - timedelta(minutes=1), risk_ready_at=done)


class TradingWindowTests(TestCase):
    def exit(self, holding, order=OrderType.MARKET_ON_CLOSE):
        return planned_exit_window(calendar(), date(2026, 11, 27), at(DAYS[0], 9, 30), holding, order)

    def test_past_open_and_exact_cutoff_cannot_get_friday_opening_fill(self):
        for hour, minute in ((9, 28), (9, 31)):
            with self.subTest(hour=hour, minute=minute):
                opportunity = entry(OrderType.MARKET_ON_OPEN, at(DAYS[0], hour, minute))
                self.assertEqual(opportunity.earliest_fill, at("2026-11-30", 9, 30))
                self.assertEqual(opportunity.send_at, at("2026-11-30", 8))
        opportunity = entry(OrderType.MARKET_ON_OPEN, at(DAYS[0], 9, 27))
        self.assertEqual(opportunity.earliest_fill, at(DAYS[0], 9, 30))

    def test_strategy_deadline_stops_the_signal_from_rolling_into_next_session(self):
        day = DAYS[0]
        self.assertIsNone(earliest_entry(
            calendar(), OrderType.MARKET_ON_OPEN, input_visible_at=at(day, 9),
            strategy_ready_at=at(day, 9, 15), risk_ready_at=at(day, 9, 27),
            entry_deadline=at(day, 9, 25)))

    def test_early_close_has_its_own_strict_submission_cutoff(self):
        available = entry(OrderType.MARKET_ON_CLOSE, at(DAYS[0], 12, 54))
        self.assertEqual(available.earliest_fill, at(DAYS[0], 13))
        self.assertEqual(available.submission_cutoff, at(DAYS[0], 12, 55))
        unavailable = entry(OrderType.MARKET_ON_CLOSE, at(DAYS[0], 12, 55))
        self.assertEqual(unavailable.earliest_fill, at("2026-11-30", 16))

    def test_all_holding_class_endpoints_are_inclusive_session_counts(self):
        bounds = ((HoldingClass.SHORT, "2026-11-27", "2026-12-01", 3),
                  (HoldingClass.MEDIUM, "2026-12-02", "2026-12-10", 7),
                  (HoldingClass.LONG, "2026-12-11", "2027-01-11", 20))
        for holding, first, last, count in bounds:
            with self.subTest(holding=holding):
                window = self.exit(holding)
                self.assertEqual((window.sessions[0].day.isoformat(), window.sessions[-1].day.isoformat(),
                                  len(window.sessions)), (first, last, count))
                self.assertEqual(window.cutoff, at(last, 15, 55))
                self.assertIsNone(window.next_opportunity(window.cutoff))
                just_before = window.next_opportunity(window.cutoff - timedelta(microseconds=1))
                self.assertEqual(just_before.earliest_fill, at(last, 16))
        open_exit = self.exit(HoldingClass.SHORT, OrderType.MARKET_ON_OPEN)
        self.assertEqual(len(open_exit.sessions), 3)
        self.assertEqual(open_exit.opens_at, at(DAYS[0], 9, 30))
        self.assertEqual(open_exit.next_opportunity(open_exit.opens_at).send_at, at("2026-11-30", 8))

    def test_early_close_and_actual_fill_time_are_preserved(self):
        window = self.exit(HoldingClass.SHORT)
        opportunity = window.next_opportunity(at(DAYS[0], 11))
        done = record_exit(window, opportunity, filled_at=at(DAYS[0], 13), reason=None)
        missed = record_exit(window, opportunity, filled_at=None, reason="auction_cancelled")
        late = record_exit(window, opportunity, filled_at=at("2026-12-02", 9, 30), reason="halt")
        protected = record_protective_exit(window.position_opened_at, at(DAYS[0], 10), reason="stop")
        self.assertEqual((done.kind, missed.kind, late.kind, protected.kind),
                         ("filled", "unfilled", "delayed", "protective"))
        self.assertEqual((missed.reason, late.filled_at, protected.filled_at),
                         ("auction_cancelled", at("2026-12-02", 9, 30), at(DAYS[0], 10)))
        record = late.journal_record()
        self.assertEqual(record["intended"]["earliest_fill"], done.filled_at.isoformat())
        self.assertEqual(record["filled_at"], late.filled_at.isoformat())
        self.assertEqual(record["reason"], "halt")

    def test_preconditions_and_truncated_calendar_fail_closed(self):
        with self.assertRaises(ValueError):
            earliest_entry(calendar(), OrderType.MARKET_ON_OPEN, input_visible_at=at(DAYS[0], 9),
                           strategy_ready_at=at(DAYS[0], 8), risk_ready_at=at(DAYS[0], 9))
        with self.assertRaises(ValueError):
            planned_exit_window(calendar(), date.fromisoformat(DAYS[-1]), at(DAYS[-1], 9, 30),
                                HoldingClass.SHORT, OrderType.MARKET_ON_CLOSE)
