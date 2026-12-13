from dataclasses import replace
import json
from datetime import date, datetime, timedelta, timezone
from unittest import TestCase

from review.source_timing import (
    Checkpoint, Mode, Requirement, VisibilityPlan, VisibilitySample, assess_visibility, capture_visibility,
)
from risk.portfolio import Holding, Portfolio, RiskLimits
from api_history import HistoricalStream
from api_history_selection import capture_visible_price_selection, replay_price_group_selection
import test_api_history as history


DAY = date(2026, 12, 10)
NOW = datetime(2026, 12, 11, 17, tzinfo=timezone.utc)
NEXT = NOW + timedelta(days=1)
WINDOW = timedelta(minutes=5)
LIMITS = RiskLimits("offline-risk-v1", 50_000, 30_000, 60)
AAPL = Requirement("XNAS:AAPL", "a" * 64, (DAY,))
ONDS = Requirement("XNAS:ONDS", "b" * 64, (DAY,))
PLAN = VisibilityPlan("fixture-plan", "fixture-strategy", "fixture-source", "fixture-eod", "fixture-config",
                      Mode.CONTROLLED, (Checkpoint(NOW, (AAPL, ONDS)), Checkpoint(NEXT, (AAPL, ONDS))),
                      10_000, 0, timedelta(seconds=30), WINDOW, WINDOW)


def sample(slot, req, delay=0, **changes):
    default = dict(mode=Mode.CONTROLLED, plan_fingerprint=PLAN.fingerprint, decision_at=slot,
                   instrument=req.instrument, source=PLAN.source, config_version=PLAN.config_version,
                   contract_hash=req.contract_hash, sessions=req.sessions,
                   confirmed_at=slot + timedelta(seconds=delay), evidence_ref=f"fixture-{delay}-{req.instrument}")
    return VisibilitySample(**dict(default, **changes))


class PrimarySourceTimingTests(TestCase):
    def report(self, samples, **changes):
        portfolios = {at: Portfolio(0, 10_000, (Holding("XNAS:AAPL", 5, 1_000, at, 5),))
                      for at in (NOW, NEXT)}
        parameters = dict(portfolios=portfolios, risk_limits=LIMITS, reviewed_until=NEXT + WINDOW)
        return assess_visibility(PLAN, tuple(samples), **dict(parameters, **changes))

    def test_controlled_late_source_blocks_affected_entry_and_keeps_aapl_risk_review(self):
        report = self.report((sample(NOW, AAPL), sample(NOW, ONDS, 75),
                              sample(NEXT, AAPL, -3), sample(NEXT, ONDS, 0)))
        self.assertEqual((report.mode, report.planned_decisions, report.timely_decisions, report.orders_sent),
                         (Mode.CONTROLLED, 2, 1, 0))
        self.assertEqual((report.late_instruments, report.missing_instruments), (1, 0))
        self.assertEqual(report.failures, ("timely_decision_coverage", "max_lateness"))
        first = report.decisions[0]
        self.assertEqual({row.instrument: row.data_ready_for_new_buy for row in first.instruments},
                         {"XNAS:AAPL":True, "XNAS:ONDS":False})
        self.assertEqual([(h.instrument, h.exposure_minor) for h in first.holding_reviews], [("XNAS:AAPL", 5_000)])
        print("TIMING_CONTROLLED_RESULT=" + json.dumps(dict(
            mode=report.mode.value, planned=report.planned_decisions, timely=report.timely_decisions,
            late=report.late_instruments, missing=report.missing_instruments, failures=report.failures,
            order_count=report.orders_sent, late_instrument="XNAS:ONDS",
            open_holding_reviewed="XNAS:AAPL"), sort_keys=True))

    def test_partial_evidence_stays_missing_and_does_not_remove_a_decision(self):
        report = self.report((sample(NOW, ONDS, sessions=()), sample(NOW, AAPL),
                              sample(NEXT, AAPL), sample(NEXT, ONDS)))
        self.assertEqual((report.planned_decisions, report.timely_decisions, report.missing_instruments), (2,1,1))
        self.assertEqual(report.failures, ("timely_decision_coverage", "missing_instruments"))

    def test_mixed_mode_wrong_config_and_open_observation_window_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "outside the frozen"):
            self.report((sample(NOW, ONDS, mode=Mode.OBSERVED),))
        with self.assertRaisesRegex(ValueError, "outside the frozen"):
            self.report((sample(NOW, ONDS, config_version="different"),))
        with self.assertRaisesRegex(ValueError, "outside the frozen"):
            self.report((sample(NOW, ONDS, -301),))
        with self.assertRaisesRegex(ValueError, "outside the frozen"):
            self.report((sample(NOW, ONDS, plan_fingerprint=replace(PLAN, max_missing_instruments=1).fingerprint),))
        with self.assertRaisesRegex(ValueError, "has not finished"):
            self.report((), reviewed_until=NEXT)

    def test_first_complete_evidence_controls_even_if_samples_arrive_out_of_order(self):
        report = self.report((sample(NOW, ONDS, 60), sample(NOW, ONDS, -1), sample(NOW, AAPL),
                              sample(NEXT, AAPL), sample(NEXT, ONDS)))
        self.assertEqual((report.timely_decisions, report.late_instruments, report.failures), (2,0,()))


class TimingArchiveEvidenceTests(TestCase):
    setUpClass = history.HistoricalReadPostgresTests.__dict__["setUpClass"]
    connect = history.HistoricalReadPostgresTests.__dict__["connect"]

    def test_real_postgresql_snapshot_generates_receipt_linked_visibility_evidence(self):
        contract = history.contract(schema_version="fixture-orderfree-v1")
        with self.connect() as db:
            history.persist_batch(db, **history.batch("fixture-timing-db", contract, "fixture-observation",
                                  history.TIME_A, {history.DAY_A: "10.50"}))
            stream = HistoricalStream("fixture-timing-db", contract.instrument_id, history.metadata(contract),
                                      (history.DAY_A,))
            selection = capture_visible_price_selection(db, streams=(stream,))
        selected = selection.prices[0]
        req = Requirement(selected.instrument_id, selected.contract_hash, (history.DAY_A,))
        point = Checkpoint(selected.cutoff + timedelta(seconds=10), (req,))
        plan = replace(PLAN, source=stream.source_id, checkpoints=(point,))
        with self.connect() as db:
            sample = capture_visibility(db, plan, point, stream)
        self.assertEqual(sample.plan_fingerprint, plan.fingerprint)
        self.assertEqual(len(sample.evidence_ref), 64)
        self.assertGreaterEqual(sample.confirmed_at, selected.cutoff)
        report = assess_visibility(plan, (sample,), portfolios={point.at:Portfolio(0, 0)}, risk_limits=LIMITS,
                                   reviewed_until=point.at + WINDOW)
        self.assertEqual((report.timely_decisions, report.orders_sent, report.failures), (1,0,()))
        with self.assertRaisesRegex(ValueError, "requires its archive receipt"):
            assess_visibility(plan, (replace(sample, archive_receipt=b"changed"),),
                              portfolios={point.at:Portfolio(0, 0)}, risk_limits=LIMITS,
                              reviewed_until=point.at + WINDOW)

    def test_observed_read_rejects_a_profile_label_without_bound_archive_evidence(self):
        contract = history.contract(schema_version="fixture-orderfree-v1")
        source = "fixture-unbound-source"
        with self.connect() as db:
            history.persist_batch(db, **history.batch(source, contract, "fixture-unbound", history.TIME_A,
                                                     {history.DAY_A: "10.50"}))
            stream = HistoricalStream(source, contract.instrument_id, history.metadata(contract), (history.DAY_A,))
            group, = capture_visible_price_selection(db, streams=(stream,)).prices
            need = Requirement(group.instrument_id, group.contract_hash, (history.DAY_A,))
            point = Checkpoint(group.cutoff, (need,))
            with self.assertRaisesRegex(ValueError, "profile|manifest"):
                plan = replace(PLAN, source=source, mode=Mode.OBSERVED, config_version="e" * 64,
                               checkpoints=(point,))
                capture_visibility(db, plan, point, stream)

    def test_mixed_profiles_across_two_sessions_are_rejected_and_old_receipt_still_replays(self):
        # A previous invocation leaves an intentionally conflicting revision.
        from uuid import uuid4
        source = "fixture-two-" + uuid4().hex
        contract = history.contract(schema_version="fixture-orderfree-v1")
        days = (history.DAY_A, history.DAY_B)
        stream = HistoricalStream(source, contract.instrument_id, history.metadata(contract), days)
        with self.connect() as db:
            first = history.batch(source, contract, "first", history.TIME_A, {history.DAY_A: "10.5"})
            second = history.batch(source, contract, "second", history.TIME_B, {history.DAY_B: "11"})
            history.persist_batch(db, **first)
            history.persist_batch(db, **second)
            group, = capture_visible_price_selection(db, streams=(stream,)).prices
            proof = first["provenance"]
            need = Requirement(stream.instrument_id, group.contract_hash, days, proof.manifest_hash)
            point = Checkpoint(group.cutoff, (need,))
            plan = replace(PLAN, source=source, mode=Mode.OBSERVED, checkpoints=(point,),
                           config_version=proof.profile_config_hash)
            before = capture_visibility(db, plan, point, stream)
            self.assertEqual(len(before.request_documents), 2)

            later = history.batch(source, contract, "later", history.TIME_C,
                                  {history.DAY_A: "12", history.DAY_C: "12"})
            alternate = replace(later["provenance"], profile_config_hash="d" * 64)
            history.persist_batch(db, **dict(later, provenance=alternate, config_version=alternate.config_version))
            with self.assertRaisesRegex(ValueError, "profile or availability manifest"):
                capture_visibility(db, plan, point, stream)
            replayed = replay_price_group_selection(db, receipt=before.archive_receipt, receipt_sha256=before.evidence_ref)
            self.assertEqual({row.request_document for row in replayed.prices[0].prices}, set(before.request_documents))

    def test_observed_mode_requires_archive_receipt_even_with_in_scope_sample(self):
        need = replace(ONDS, manifest_hash="d" * 64)
        plan = replace(PLAN, mode=Mode.OBSERVED, config_version="e" * 64, checkpoints=(Checkpoint(NOW, (need,)),))
        asserted = sample(NOW, need, mode=Mode.OBSERVED, config_version=plan.config_version,
                          plan_fingerprint=plan.fingerprint)
        with self.assertRaisesRegex(ValueError, "requires its archive receipt"):
            assess_visibility(plan, (asserted,), portfolios={NOW:Portfolio(0, 0)},
                              risk_limits=LIMITS, reviewed_until=NOW + WINDOW)
