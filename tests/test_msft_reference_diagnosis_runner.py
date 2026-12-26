"""Synthetic profiles and transports. No real ledger, keys or requests are used."""
from contextlib import redirect_stdout
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import run_msft_reference_diagnosis as runner
from review.msft_reference_diagnosis import POLICY, DEFINITION_KEYS
from review.msft_reference_final_check import frozen_controls


def design():
    # Fictional calendar, with mandatory event/pre-event pairs and fixed endpoints.
    events = [date(y, m, 10) for y in range(2021, 2027) for m in (2, 5, 8, 11)]

    def span(first, last, count, forced):
        values = {first, last, *forced}
        for i in range((last - first).days + 1):
            if len(values) >= count: break
            values.add(first + timedelta(days=i))
        return tuple(sorted(values))

    forced = {v for e in events for v in (e - timedelta(days=1), e)}
    warm = span(date(2020, 12, 10), date(2021, 12, 10), 253, {v for v in forced if v.year == 2021})
    evaluation = span(date(2021, 12, 13), date(2026, 12, 10), 1254, {v for v in forced if v.year >= 2022})
    calendar = dict(version="ref01-msft-calendar-v1", instrument="XNAS:MSFT", sessions=[d.isoformat() for d in warm + evaluation])
    manifest = dict(instrument="XNAS:MSFT", currency="USD", cash_events=[dict(ex_date=d.isoformat()) for d in events])
    selected = tuple(sorted(forced | {warm[0], evaluation[-1]}))
    return calendar, manifest, selected


class DiagnosisRunnerGuards(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "probe"; self.root.mkdir()
        self.code = Path(self.temp.name) / "code"
        names = {"review/msft_reference_probe.py", "scripts/run_msft_reference_probe.py",
                 "ingestion/api_pilot_read.py", "ingestion/api_runtime.py", *runner.EXTRA_FILES}
        for name in names:
            p = self.code / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_text("# synthetic code fixture\n")
        self.today = datetime.now(timezone.utc).date().isoformat()
        calendar, manifest, selected = design()
        self.days = tuple(date.fromisoformat(d) for d in calendar["sessions"])
        data = {"calendar-plan.json": calendar, "issuer-manifest.json": manifest,
                "selection-plan.json": {"dates": [d.isoformat() for d in selected]}}
        for name, value in data.items(): (self.root / name).write_text(json.dumps(value))
        digest = lambda name: sha256((self.root / name).read_bytes()).hexdigest()
        baseline = dict(symbol="MSFT", status="contract_validated", calendar_plan_sha256=digest("calendar-plan.json"),
                        twelve={"response_sha256": "a" * 64})
        (self.root / "baseline-receipt.json").write_text(json.dumps(baseline))
        review = dict(status="issuer_cash_split_controls_validated", manifest_sha256=digest("issuer-manifest.json"),
                      baseline_result_sha256=digest("baseline-receipt.json"))
        (self.root / "issuer-review.json").write_text(json.dumps(review))
        definitions = dict(version="ref01-msft-definitions-v1", instrument="XNAS:MSFT", sources={
            source: {k: dict(status="unknown", statement="synthetic unknown", evidence="synthetic fixture")
                     for k in DEFINITION_KEYS} for source in ("twelve", "sip")})
        prior = dict(symbol="MSFT", status="compared", sip_requests=2, sip_hashes=["x", "y"],
                     twelve={"response_sha256": "a" * 64},
                     result=dict(control_dates=50, price_fields=200, equal_price_fields=200, different_price_fields=0))
        for name, value in (("diagnostic-policy.json", POLICY), ("source-definitions.json", definitions),
                            ("prior-comparison.json", prior)):
            (self.root / name).write_text(json.dumps(value))
        self.access = dict(approved=True, reviewed_on=self.today, valid_until=self.today,
            account="alpaca-paper-personal", purpose="private-memory-comparison", identity_reference="synthetic identity",
            rights_reference="synthetic rights", quota_reference="synthetic quota", sip_max_requests=2, out_of_pocket_usd=0)
        (self.root / "access.json").write_text(json.dumps(self.access))
        (self.root / "config.json").write_text("{}")
        self.plan = dict(version="ref01-msft-diagnosis-v1", instrument="XNAS:MSFT", source_id="twelve-basic-pilot",
            account_ref="twelve-personal-basic", quota_scope="twelve-personal-basic", ledger_container_path=str(runner.LEDGER),
            twelve_endpoint="https://api.twelvedata.com/time_series", sip_origin="https://data.alpaca.markets",
            sip_path="/v2/stocks/MSFT/bars", feed="sip", adjustment="raw", asof="-", currency="USD",
            max_twelve_requests=1, max_twelve_credits=1, max_sip_requests=2, max_retries=0, max_spend_usd=0, max_wall_seconds=120,
            input_sha256={name: digest(name) for name in runner.INPUTS}, runtime_config_sha256=digest("config.json"),
            access_sha256=digest("access.json"), rule_sha256=runner.code_bindings(self.code),
            approval={**dict.fromkeys(runner.APPROVALS, True), "valid_on_utc": self.today})
        self.save_plan()

    def save_plan(self):
        (self.root / "comparison-plan.json").write_text(json.dumps(self.plan))

    def fake_runtime(self):
        client = Mock(); client.policy = SimpleNamespace(max_attempts=1, total_seconds=60)
        client.monotonic.return_value = 100.0
        client.wall.return_value = datetime.now(timezone.utc).timestamp()
        client.credentials.snapshot.return_value = SimpleNamespace(secret="synthetic-twelve-secret")
        client.credentials.assert_active = Mock()
        profile = Mock(account_ref="twelve-personal-basic", quota_scope="twelve-personal-basic",
            endpoint="https://api.twelvedata.com/time_series", rights_review_date=self.today, review_due_date=self.today)
        profile.assert_ready = Mock()
        contract = SimpleNamespace(symbol="MSFT", instrument_id="XNAS:MSFT", schema_version="us-equity-eod-raw-ohlcv-v2")
        return client, profile, contract

    def fake_twelve(self, *args, **kwargs):
        kwargs["entry"].update(response_sha256=getattr(self, "new_hash", "a" * 64), credit_reserved=True, request_started=True)
        doc = dict(status="ok", meta=dict(symbol="MSFT", interval="1day", currency="USD", exchange="NASDAQ",
            mic_code="XNGS", type="Common Stock", exchange_timezone="America/New_York"),
            values=[dict(datetime=d.isoformat(), open="10", high="12", low="9", close="11", volume="100") for d in reversed(self.days)])
        return kwargs["parse"](doc, datetime.now(timezone.utc))

    def fake_sip(self, target, key, secret):
        token = parse_qs(urlsplit(target).query).get("page_token", [None])[0]
        chosen = self.days[:1000] if token is None else self.days[1000:]
        bars = [dict(t=datetime.combine(d, time(0), ZoneInfo("America/New_York")).isoformat(),
                     o=10, h=12, l=9, c=11, v=100) for d in chosen]
        return json.dumps(dict(symbol="MSFT", bars=bars, next_page_token="next" if token is None else None)).encode()

    def execute(self, *, failure=False):
        with patch.object(runner, "credentials", return_value=("synthetic-key", "synthetic-alpaca-secret")), \
             patch.object(runner, "load_runtime", return_value=self.fake_runtime()), \
             patch.object(runner, "utc_now", return_value=datetime.now(timezone.utc)), \
             patch.object(runner, "sync_directory"), \
             patch.object(runner, "read_audit_response", side_effect=self.fake_twelve) as twelve, \
             patch.object(runner, "sip_read", side_effect=ValueError("synthetic-alpaca-secret") if failure else self.fake_sip) as sip, \
             redirect_stdout(io.StringIO()) as output:
            code = runner.run(self.root, self.code)
        return code, twelve.call_count, sip.call_count, output.getvalue()

    def test_locked_fifty_dates_and_two_source_observation(self):
        result, twelve, sip, output = self.execute()
        self.assertEqual((result, twelve, sip), (0, 1, 2))
        receipt = json.loads((self.root / "result.json").read_text())
        self.assertEqual(receipt["result"]["equal_price_fields"], 200)
        self.assertEqual(receipt["twelve_baseline_relation"], "same_response_bytes")
        self.assertNotIn("synthetic-alpaca-secret", output)
        self.assertNotIn("synthetic-twelve-secret", output)
        self.assertTrue((self.root / "sip-2.claim").exists())
        self.assertEqual(receipt["result"]["diagnosis"]["histograms"]["price_usd"], {"zero": 200})
        self.assertFalse(receipt["result"]["decision_packet"]["paper_approved"])
        self.assertEqual(receipt["prior_observation_relation"]["twelve"], "same_response_bytes")

    def test_new_response_bytes_remain_a_new_observation(self):
        self.new_hash = "b" * 64
        self.assertEqual(self.execute()[0], 0)
        self.assertEqual(json.loads((self.root / "result.json").read_text())["twelve_baseline_relation"], "new_observation")

    def test_failed_attempt_preserves_claims_and_cannot_restart(self):
        code, twelve, sip, output = self.execute(failure=True)
        self.assertEqual((code, twelve, sip), (1, 1, 1))
        self.assertTrue((self.root / "started").exists())
        self.assertTrue((self.root / "sip-1.claim").exists())
        self.assertNotIn("synthetic-alpaca-secret", output)
        with self.assertRaisesRegex(ValueError, "prior_attempt_requires_review"):
            runner.checked_inputs(self.root, self.code, self.today)

    def test_missing_approval_blocks_before_credentials_or_network(self):
        for flag in ("approved_for_fetch", "diagnostic_retention_reviewed", "source_definitions_reviewed", "use_scope_reviewed"):
            self.plan["approval"][flag] = False; self.save_plan()
            with self.subTest(flag=flag), patch.object(runner, "credentials") as credentials, patch.object(runner, "load_runtime") as load:
                with self.assertRaisesRegex(ValueError, "profile_not_approved_or_expired"): runner.run(self.root, self.code)
                credentials.assert_not_called(); load.assert_not_called()
            self.plan["approval"][flag] = True
        self.save_plan()

    def test_wrong_budget_ledger_or_feed_rejected(self):
        for key, value in (("max_sip_requests", 3), ("max_twelve_credits", True), ("max_spend_usd", 1),
                           ("ledger_container_path", "/new/quota.sqlite"), ("feed", "iex"), ("asof", "2026-12-10")):
            old = self.plan[key]; self.plan[key] = value; self.save_plan()
            with self.subTest(key=key):
                with self.assertRaises(ValueError): runner.checked_inputs(self.root, self.code, self.today)
            self.plan[key] = old
        self.save_plan()

    def test_changed_input_code_and_config_are_rejected(self):
        for path in (self.root / "selection-plan.json", self.root / "diagnostic-policy.json", self.root / "prior-comparison.json", self.root / "source-definitions.json", self.code / "ingestion/api_runtime.py", self.root / "config.json"):
            original = path.read_bytes(); path.write_bytes(original + b"\n")
            with self.assertRaises(ValueError): runner.checked_inputs(self.root, self.code, self.today)
            path.write_bytes(original)

    def test_expired_review_and_changed_access(self):
        with self.assertRaises(ValueError): runner.checked_inputs(self.root, self.code, "2000-01-01")
        (self.root / "access.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "access_changed"): runner.checked_inputs(self.root, self.code, self.today)

    def test_calendar_and_event_controls_cannot_be_substituted(self):
        calendar, manifest, selected = design()
        days, actual, _ = frozen_controls(calendar, manifest)
        self.assertEqual(actual, selected)
        self.assertEqual(len(actual), 50)
        manifest["cash_events"].pop()
        with self.assertRaises(ValueError): frozen_controls(calendar, manifest)


if __name__ == "__main__":
    unittest.main()
