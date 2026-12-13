from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import unittest
from uuid import uuid4

from api_history import HistoricalStream
from api_history_selection import replay_price_group_selection
from api_storage import persist_batch
from execution.protective_bounds import DailyRange, ExitCosts, long_exit_bounds
from execution.trading_windows import Auction, HoldingClass, OrderType, TradingCalendar, TradingSession
from strategies.decision_timing import (
    InputOrigin, StrategyTiming, capture_decision, opening_volume_cap, reconstruct_decision,
)
import test_api_history as history
from test_trading_windows import at, calendar


D = Decimal


class DecisionTimingPostgresTests(unittest.TestCase):
    setUpClass = history.HistoricalReadPostgresTests.__dict__["setUpClass"]
    connect = history.HistoricalReadPostgresTests.__dict__["connect"]

    def setUp(self):
        self.db = self.connect()
        self.addCleanup(self.db.close)
        self.source = "opening-size-" + uuid4().hex
        self.contract = history.contract(schema_version="fixture-open-volume-v1")
        self.decision_at = datetime(2026, 9, 30, 13, tzinfo=timezone.utc)
        self.open = self.decision_at + timedelta(minutes=30)
        stop = self.decision_at + timedelta(hours=7)
        session = TradingSession(history.DAY_B,
            Auction(self.decision_at, self.open - timedelta(minutes=2), self.open),
            Auction(self.open, stop - timedelta(minutes=5), stop))
        self.timing = StrategyTiming("fixture-entry-v1", TradingCalendar("fixture-calendar-v1", (session,)),
                                     OrderType.MARKET_ON_OPEN, OrderType.MARKET_ON_CLOSE, HoldingClass.SHORT,
                                     self.open - timedelta(minutes=5))
        self.streams = (HistoricalStream(
            self.source, self.contract.instrument_id, history.metadata(self.contract), (history.DAY_A,)
        ),)

    def save(self, request, time, rows):
        values = history.batch(self.source, self.contract, request, time, {day: close for day, close, _ in rows})
        values["rows"] = [stored[:-1] + (volume,) for stored, (_, _, volume) in zip(values["rows"], rows, strict=True)]
        persist_batch(self.db, **values)

    def evaluate(self):
        decision = reconstruct_decision(self.db, streams=self.streams, timing=self.timing, cutoff=self.decision_at)
        opportunity = decision.entry(strategy_ready_at=self.decision_at + timedelta(minutes=1),
                                     risk_ready_at=self.decision_at + timedelta(minutes=2))
        source = decision.archive.prices[0]
        shares = opening_volume_cap(decision, opportunity, source_id=self.source,
                                    instrument_id=self.contract.instrument_id, contract_hash=source.contract_hash,
                                    participation_bps=100)
        self.assertEqual(opportunity.earliest_fill, self.open)
        self.assertEqual(decision.origin, InputOrigin.RECONSTRUCTED)
        self.assertEqual(decision.timing.calendar.version, "fixture-calendar-v1")
        record = decision.entry_record(strategy_ready_at=self.decision_at + timedelta(minutes=1),
                                       risk_ready_at=self.decision_at + timedelta(minutes=2))
        saved = json.loads(json.dumps(record))
        self.assertEqual(saved["input_origin"], "reconstructed")
        self.assertEqual(saved["strategy_version"], "fixture-entry-v1")
        self.assertEqual(saved["entry"]["submission_cutoff"], (self.open - timedelta(minutes=5)).isoformat())
        expired = decision.entry(strategy_ready_at=self.decision_at + timedelta(minutes=1),
                                 risk_ready_at=self.timing.entry_deadline)
        self.assertIsNone(expired)
        replayed = replay_price_group_selection(self.db, receipt=saved["archive_receipt"].encode("ascii"),
                                                 receipt_sha256=saved["archive_receipt_sha256"])
        self.assertEqual(replayed, decision.archive)
        return shares, decision.archive.receipt_sha256

    def test_corrected_final_daily_volume_cannot_change_opening_size(self):
        self.save("prior-session", history.TIME_A, [(history.DAY_A, "10.50", 10_000)])
        self.save("day-final", history.TIME_B, [
            (history.DAY_A, "10.50", 10_000), (history.DAY_B, "11.25", 80_000)])
        baseline = self.evaluate()
        self.save("day-correction", history.TIME_C, [
            (history.DAY_A, "10.50", 10_000), (history.DAY_B, "11.25", 800_000),
            (history.DAY_C, "12", 200_000)])
        later_stream = (HistoricalStream(
            self.source, self.contract.instrument_id, history.metadata(self.contract), (history.DAY_B,)
        ),)
        later = reconstruct_decision(self.db, streams=later_stream, timing=self.timing, cutoff=history.TIME_C)
        self.assertEqual(later.archive.prices[0].prices[0].volume, 800_000)
        self.assertEqual(baseline[0], 100)
        self.assertEqual(self.evaluate(), baseline)

    def test_captured_input_has_an_explicit_origin(self):
        self.save("prior-session", history.TIME_A, [(history.DAY_A, "10.50", 10_000)])
        decision = capture_decision(self.db, streams=self.streams, timing=self.timing)
        self.assertEqual(decision.origin, InputOrigin.CAPTURED)
        self.assertEqual(decision.archive.prices[0].prices[0].request_id, "prior-session")
        self.assertEqual(decision.timing, self.timing)


class ProtectiveBoundsTests(unittest.TestCase):
    session = calendar().sessions[1]
    costs = ExitCosts("fixture-costs-v1", D("0.10"), D("2"))

    def bound(self, opening, high, low, opened_at=None):
        return long_exit_bounds(self.session, opened_at=opened_at or at("2026-11-27", 10),
                                opening_cost=D("1002"), shares=100, stop=D("9"), target=D("12"),
                                bar=DailyRange(D(opening), D(high), D(low)), costs=self.costs)

    def test_same_bar_keeps_both_paths_and_the_sign_change_after_costs(self):
        results = self.bound("10", "13", "8")
        self.assertEqual(results.cost_version, "fixture-costs-v1")
        self.assertEqual([outcome.trigger for outcome in results.outcomes], ["stop", "target"])
        self.assertEqual(results.pnl_interval, (D("-114"), D("196")))

    def test_open_gap_resolves_order_and_untouched_orders_have_no_fill(self):
        self.assertEqual(self.bound("8", "13", "7").pnl_interval, (D("-214"), D("-214")))
        self.assertEqual(self.bound("13", "14", "8").pnl_interval, (D("286"), D("286")))
        self.assertIsNone(self.bound("10", "11", "9.50").pnl_interval)

    def test_daily_bounds_require_an_already_open_position(self):
        with self.assertRaises(ValueError):
            self.bound("10", "13", "8", self.session.opening.scheduled_fill)
