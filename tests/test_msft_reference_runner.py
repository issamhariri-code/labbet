"""Synthetic design and runner guards, with no Docker, account or network calls."""
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from api_contracts import ApiFailure
from review.msft_reference_probe import APPROVALS, REQUEST, checked_calendar
import run_msft_reference_probe as runner


def design():
    # Deliberately synthetic ordered dates; this tests binding, not exchange calendars.
    warm = [date(2020, 12, 10) + timedelta(days=i) for i in range(252)] + [date(2021, 12, 10)]
    evaluation = [date(2021, 12, 13) + timedelta(days=i) for i in range(1253)] + [date(2026, 12, 10)]
    calendar = dict(version="ref01-msft-calendar-v1", purpose="reference_history_input_validation",
        instrument="XNAS:MSFT", currency="USD", basis="raw", timezone="America/New_York",
        sessions=[d.isoformat() for d in warm + evaluation], total_sessions=1507,
        warmup={"from": "2020-12-10", "through": "2021-12-10", "sessions": 253},
        evaluation={"from": "2021-12-13", "through": "2026-12-10", "sessions": 1254})
    raw = json.dumps(calendar).encode()
    today = datetime.now(timezone.utc).date().isoformat()
    plan = dict(version="ref01-msft-fetch-control-v1", instrument="XNAS:MSFT",
        source_id="twelve-basic-pilot", account_ref="twelve-personal-basic", quota_scope="twelve-personal-basic",
        endpoint="https://api.twelvedata.com/time_series", price_schema="us-equity-eod-raw-ohlcv-v2",
        request=dict(REQUEST), max_twelve_requests=1, max_twelve_credits=1, max_sip_requests=0,
        max_retries=0, max_spend_usd=0, calendar_plan_sha256=sha256(raw).hexdigest(),
        approval={**dict.fromkeys(APPROVALS, True), "valid_on_utc": today},
        ledger_container_path=str(runner.LEDGER))
    return plan, raw, today


class DesignGuards(unittest.TestCase):
    def test_locked_period_and_explicit_review(self):
        plan, raw, today = design()
        self.assertEqual(len(checked_calendar(plan, raw, today)), 1507)
        for key in APPROVALS:
            with self.subTest(key=key):
                changed = deepcopy(plan); changed["approval"][key] = False
                with self.assertRaises(ValueError): checked_calendar(changed, raw, today)

    def test_expired_review_and_changed_hash(self):
        plan, raw, today = design()
        with self.assertRaises(ValueError): checked_calendar(plan, raw, "2000-01-01")
        with self.assertRaises(ValueError): checked_calendar(plan, raw + b" ", today)

    def test_no_extra_symbol_retry_credit_or_paid_budget(self):
        plan, raw, today = design()
        for key, value in (("max_twelve_requests", 2), ("max_twelve_credits", True),
                           ("max_sip_requests", 1), ("max_retries", 1), ("max_spend_usd", 1)):
            with self.subTest(key=key):
                changed = deepcopy(plan); changed[key] = value
                with self.assertRaises(ValueError): checked_calendar(changed, raw, today)
        plan["request"]["symbol"] = "ONDS"
        with self.assertRaises(ValueError): checked_calendar(plan, raw, today)

    def test_bad_period_and_duplicate_or_missing_sessions(self):
        plan, raw, today = design()
        for kind in ("short", "duplicate", "period"):
            with self.subTest(kind=kind):
                doc = json.loads(raw)
                if kind == "short": doc["sessions"].pop()
                if kind == "duplicate": doc["sessions"][1] = doc["sessions"][0]
                if kind == "period": doc["warmup"]["sessions"] = 252
                changed_raw = json.dumps(doc).encode(); plan["calendar_plan_sha256"] = sha256(changed_raw).hexdigest()
                with self.assertRaises(ValueError): checked_calendar(plan, changed_raw, today)


class RunnerGuards(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "probe"; self.root.mkdir()
        self.code = Path(self.temp.name) / "code"
        for name in ("review/msft_reference_probe.py", "scripts/run_msft_reference_probe.py",
                     "ingestion/api_pilot_read.py", "ingestion/api_runtime.py"):
            p = self.code / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_text("# synthetic fixture\n")
        self.plan, raw, self.today = design()
        (self.root / "calendar-plan.json").write_bytes(raw)
        (self.root / "config.json").write_text("{}")
        self.plan["runtime_config_sha256"] = sha256(b"{}").hexdigest()
        self.plan["rule_sha256"] = runner.code_bindings(self.code)
        self.save_plan()

    def save_plan(self):
        (self.root / "fetch-control-profile.json").write_text(json.dumps(self.plan))

    def fake_runtime(self):
        client = Mock()
        client.policy = SimpleNamespace(max_attempts=1, total_seconds=60)
        client.monotonic.return_value = 100.0
        client.wall.return_value = datetime.now(timezone.utc).timestamp()
        client.credentials.snapshot.return_value = SimpleNamespace(secret="synthetic-secret-only")
        client.credentials.assert_active = Mock()
        profile = Mock(account_ref="twelve-personal-basic", quota_scope="twelve-personal-basic",
            endpoint="https://api.twelvedata.com/time_series", rights_review_date=self.today,
            review_due_date=self.today)
        profile.assert_ready = Mock()
        contract = SimpleNamespace(symbol="MSFT", instrument_id="XNAS:MSFT", schema_version="us-equity-eod-raw-ohlcv-v2")
        return client, profile, contract

    def test_code_or_config_change_blocks_before_runtime(self):
        for name in (self.code / "ingestion/api_runtime.py", self.root / "config.json"):
            original = name.read_bytes(); name.write_bytes(original + b"\n")
            with patch.object(runner, "load_runtime") as load:
                with self.assertRaises(ValueError): runner.run(self.root, self.code)
                load.assert_not_called()
            name.write_bytes(original)

    def test_ledger_change_blocks(self):
        self.plan["ledger_container_path"] = "/new/quota.sqlite"; self.save_plan()
        with self.assertRaises(ValueError): runner.load_checked_inputs(self.root, self.code, self.today)

    def test_one_call_and_no_replay_after_start(self):
        runtime = self.fake_runtime()
        with patch.object(runner, "load_runtime", return_value=runtime) as load, \
             patch.object(runner, "utc_now", return_value=datetime.now(timezone.utc)), \
             patch.object(runner, "sync_directory"), \
             patch.object(runner, "read_audit_response", return_value={"reference_ready": False}) as read, \
             redirect_stdout(io.StringIO()) as output:
            self.assertEqual(runner.run(self.root, self.code), 0)
            with self.assertRaises(ValueError): runner.run(self.root, self.code)
            self.assertEqual(read.call_count, 1)
            load.assert_called_once_with("MSFT", source_id="twelve-basic-pilot", expected_state_path=runner.LEDGER)
        self.assertTrue((self.root / "started").exists())
        self.assertNotIn("synthetic-secret-only", output.getvalue())
        result = json.loads((self.root / "result.json").read_text())
        self.assertEqual(result["status"], "contract_validated")
        self.assertIn("symbol=MSFT", read.call_args.kwargs["url"])

    def test_failed_attempt_is_preserved_and_exception_text_not_logged(self):
        with patch.object(runner, "load_runtime", return_value=self.fake_runtime()), \
             patch.object(runner, "utc_now", return_value=datetime.now(timezone.utc)), \
             patch.object(runner, "sync_directory"), \
             patch.object(runner, "read_audit_response", side_effect=ValueError("synthetic-secret-only")) as read, \
             redirect_stdout(io.StringIO()) as output:
            self.assertEqual(runner.run(self.root, self.code), 1)
            with self.assertRaises(ValueError): runner.run(self.root, self.code)
        self.assertEqual(read.call_count, 1)
        self.assertNotIn("synthetic-secret-only", output.getvalue())
        self.assertEqual(json.loads((self.root / "result.json").read_text())["code"], "stopped_requires_review")

    def test_existing_result_cannot_be_overwritten(self):
        (self.root / "result.json").write_text("original")
        with self.assertRaises(FileExistsError): runner.save_result(self.root, {"status": "new"})
        self.assertEqual((self.root / "result.json").read_text(), "original")


if __name__ == "__main__":
    unittest.main()
