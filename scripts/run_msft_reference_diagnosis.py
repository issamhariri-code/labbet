"""Reviewed one-Twelve/two-SIP memory-only audit; no order or raw-price storage."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlencode

from api_contracts import ApiFailure
from api_profiles import ProfileError
from api_state import StateRejected
from api_pilot_read import read_audit_response, sync_directory, utc_now
from api_runtime import load_runtime
from run_msft_reference_probe import code_bindings as original_bindings, save_result
from run_onds_sip import sip_read, credentials
from review.onds_sip_access import require_access
from review.onds_sip_pages import decode_page
from review.msft_reference_probe import REQUEST
from review.msft_reference_final_check import canonical_day, frozen_controls, parse_twelve, read_sip_pages
from review.msft_reference_diagnosis import diagnose, validate_design

ROOT = Path("/probe")
CODE = Path("/code")
LEDGER = Path("/trial-state/quota.sqlite")
INPUTS = ("calendar-plan.json", "selection-plan.json", "issuer-manifest.json", "issuer-review.json", "baseline-receipt.json", "diagnostic-policy.json", "source-definitions.json", "prior-comparison.json")
APPROVALS = ("approved_for_fetch", "account_review", "rights_review", "quota_checked", "identity_reviewed",
             "synthetic_tests_reviewed", "docker_tests_reviewed", "runner_code_bound", "diagnostic_retention_reviewed", "source_definitions_reviewed", "use_scope_reviewed")
EXTRA_FILES = ("scripts/run_msft_reference_diagnosis.py", "review/msft_reference_diagnosis.py", "scripts/run_msft_reference_final_check.py", "review/msft_reference_final_check.py",
    "scripts/run_onds_sip.py", "review/onds_sip_pages.py", "review/onds_sip_access.py", "review/evaluation.py",
    "review/onds_sip_pipeline.py", "review/onds_sip_diagnostic.py", "review/onds_sip_compare.py")
SAFE_CODES = frozenset(("configuration_schema", "configuration_required", "profile_mismatch",
    "profile_not_approved_or_expired", "budget_changed", "input_changed", "code_changed", "config_changed",
    "access_changed", "prior_attempt_requires_review", "plan_changed", "calendar_changed", "control_selection_changed",
    "issuer_review_changed", "baseline_changed", "runtime_binding", "config_version_reused", "rights_not_verified",
    "rights_review_expired", "credential_revoked", "credential_expired", "credential_version_reused",
    "sip_deadline", "sip_quota_limit", "sip_request_failed", "page_limit_reached", "invalid_page_token",
    "invalid_sip_envelope", "invalid_sip_bar", "extra_sip_rows", "invalid_session_time", "timezone_missing",
    "incomplete_series", "session_mismatch", "invalid_price", "invalid_volume", "invalid_ohlc",
    "source_metadata_mismatch", "price_basis_mismatch", "request_sessions_mismatch", "invalid_daily_response",
    "rate_limited", "quota", "authentication", "permission", "deadline", "clock_rollback"))


def safe_code(error):
    if isinstance(error, (ApiFailure, ProfileError, StateRejected)):
        value = getattr(error, "code", None)
    elif type(error) is ValueError and len(error.args) == 1:
        value = error.args[0]
    else:
        value = None
    return value if type(value) is str and value in SAFE_CODES else "requires_local_review"


def code_bindings(code_root):
    result = original_bindings(code_root)
    for name in EXTRA_FILES:
        result[name] = sha256((code_root / name).read_bytes()).hexdigest()
    return result


def checked_inputs(root, code_root, today):
    raw_plan = (root / "comparison-plan.json").read_bytes()
    plan = json.loads(raw_plan)
    expected = dict(version="ref01-msft-diagnosis-v1", instrument="XNAS:MSFT", source_id="twelve-basic-pilot",
        account_ref="twelve-personal-basic", quota_scope="twelve-personal-basic",
        ledger_container_path=str(LEDGER), twelve_endpoint="https://api.twelvedata.com/time_series",
        sip_origin="https://data.alpaca.markets", sip_path="/v2/stocks/MSFT/bars", feed="sip",
        adjustment="raw", asof="-", currency="USD")
    if type(plan) is not dict or any(plan.get(k) != v for k, v in expected.items()):
        raise ValueError("profile_mismatch")
    for key, value in (("max_twelve_requests", 1), ("max_twelve_credits", 1), ("max_sip_requests", 2),
                       ("max_retries", 0), ("max_spend_usd", 0), ("max_wall_seconds", 120)):
        if type(plan.get(key)) is not int or plan[key] != value:
            raise ValueError("budget_changed")
    approval = plan.get("approval")
    if (type(approval) is not dict or any(approval.get(k) is not True for k in APPROVALS)
            or approval.get("valid_on_utc") != today):
        raise ValueError("profile_not_approved_or_expired")
    if type(plan.get("input_sha256")) is not dict or set(plan["input_sha256"]) != set(INPUTS):
        raise ValueError("input_changed")
    inputs = {}
    for name in INPUTS:
        data = (root / name).read_bytes()
        if sha256(data).hexdigest() != plan["input_sha256"][name]:
            raise ValueError("input_changed")
        inputs[name] = json.loads(data)
    validate_design(inputs["diagnostic-policy.json"], inputs["source-definitions.json"], inputs["prior-comparison.json"])
    days, selected, events = frozen_controls(inputs["calendar-plan.json"], inputs["issuer-manifest.json"])
    if tuple(canonical_day(v) for v in inputs["selection-plan.json"]["dates"]) != selected:
        raise ValueError("control_selection_changed")
    review, baseline = inputs["issuer-review.json"], inputs["baseline-receipt.json"]
    if (review.get("status") != "issuer_cash_split_controls_validated"
            or review.get("manifest_sha256") != plan["input_sha256"]["issuer-manifest.json"]
            or review.get("baseline_result_sha256") != plan["input_sha256"]["baseline-receipt.json"]):
        raise ValueError("issuer_review_changed")
    if (baseline.get("symbol") != "MSFT" or baseline.get("status") != "contract_validated"
            or baseline.get("calendar_plan_sha256") != plan["input_sha256"]["calendar-plan.json"]):
        raise ValueError("baseline_changed")
    if plan.get("rule_sha256") != code_bindings(code_root):
        raise ValueError("code_changed")
    if sha256((root / "config.json").read_bytes()).hexdigest() != plan.get("runtime_config_sha256"):
        raise ValueError("config_changed")
    access_raw = (root / "access.json").read_bytes()
    if sha256(access_raw).hexdigest() != plan.get("access_sha256"):
        raise ValueError("access_changed")
    if require_access(json.loads(access_raw), datetime.fromisoformat(today).date()) != 2:
        raise ValueError("access_changed")
    if any((root / n).exists() for n in ("started", "result.json", "result.json.part", "sip-1.claim", "sip-2.claim")):
        raise ValueError("prior_attempt_requires_review")
    return plan, days, selected, events, baseline, sha256(raw_plan).hexdigest()


def run(root=ROOT, code_root=CODE):
    os.umask(0o077)
    today = datetime.now(timezone.utc).date().isoformat()
    plan, days, selected, events, baseline, plan_hash = checked_inputs(root, code_root, today)
    key, secret = credentials()
    client, profile, contract = load_runtime("MSFT", source_id=plan["source_id"], expected_state_path=LEDGER)
    with closing(client.state), closing(client.credentials):
        now = utc_now(client)
        profile.assert_ready(today=now.date(), expected_environment="production")
        if (now.date().isoformat() != today or profile.account_ref != plan["account_ref"]
                or profile.quota_scope != plan["quota_scope"] or profile.endpoint != plan["twelve_endpoint"]
                or profile.rights_review_date != today or profile.review_due_date != today
                or client.policy.max_attempts != 1 or contract.symbol != "MSFT"
                or contract.instrument_id != "XNAS:MSFT" or contract.schema_version != "us-equity-eod-raw-ohlcv-v2"):
            raise ValueError("runtime_binding")
        client.state.register(profile)
        credential = client.credentials.snapshot(profile, client.wall())
        client.credentials.assert_active(credential, client.wall())
        if sha256((root / "comparison-plan.json").read_bytes()).hexdigest() != plan_hash:
            raise ValueError("plan_changed")
        with (root / "started").open("x", encoding="utf-8") as handle:
            handle.write(now.isoformat()); handle.flush(); os.fsync(handle.fileno())
        sync_directory(root)
        deadline = client.monotonic() + 120
        entry = dict(status="started", symbol="MSFT", plan_sha256=plan_hash, twelve={}, sip_requests=0,
                     sip_hashes=[], stage="twelve")
        try:
            target = profile.endpoint + "?" + urlencode(dict(REQUEST, apikey=credential.secret))
            twelve = read_audit_response(client, profile, credential, origin="https://api.twelvedata.com",
                url=target, deadline=min(deadline, client.monotonic() + client.policy.total_seconds),
                checked_at=now, entry=entry["twelve"], parse=lambda doc, _: parse_twelve(doc, days))
            same = entry["twelve"]["response_sha256"] == baseline["twelve"]["response_sha256"]
            entry["twelve_baseline_relation"] = "same_response_bytes" if same else "new_observation"
            entry["stage"] = "sip"

            def fetch(token):
                access = json.loads((root / "access.json").read_bytes())
                if sha256((root / "access.json").read_bytes()).hexdigest() != plan["access_sha256"]:
                    raise ValueError("access_changed")
                require_access(access, datetime.now(timezone.utc).date())
                if client.monotonic() + 30 > deadline:
                    raise ValueError("sip_deadline")
                if entry["sip_requests"] >= 2:
                    raise ValueError("sip_quota_limit")
                params = dict(timeframe="1Day", feed="sip", adjustment="raw", currency="USD", asof="-",
                    sort="asc", limit="1000", start="2020-12-10T05:00:00Z", end="2026-12-11T04:59:59Z")
                if token is not None:
                    params["page_token"] = token
                entry["sip_requests"] += 1
                with (root / ("sip-" + str(entry["sip_requests"]) + ".claim")).open("x") as handle:
                    handle.write("reserved"); handle.flush(); os.fsync(handle.fileno())
                sync_directory(root)
                body = sip_read("/v2/stocks/MSFT/bars?" + urlencode(params), key, secret)
                entry["sip_hashes"].append(sha256(body).hexdigest())
                return decode_page(body)

            sip = read_sip_pages(fetch, days, 2)
            entry["stage"] = "comparison"
            for name, digest in plan["input_sha256"].items():
                if sha256((root / name).read_bytes()).hexdigest() != digest:
                    raise ValueError("input_changed")
            entry["result"] = diagnose(days, selected, events, twelve, sip)
            prior = json.loads((root / "prior-comparison.json").read_bytes())
            entry["prior_observation_relation"] = dict(
                twelve="same_response_bytes" if entry["twelve"]["response_sha256"] == prior["twelve"]["response_sha256"] else "new_observation",
                sip="same_response_bytes" if entry["sip_hashes"] == prior["sip_hashes"] else "new_observation")
            entry["result"]["decision_packet"]["source_definitions"] = json.loads((root / "source-definitions.json").read_bytes())
            entry["result"]["decision_packet"]["prior_price_differences"] = prior["result"]["different_price_fields"]
            entry["status"] = "compared"
        except Exception as error:
            entry.update(status="stopped_requires_review", code=safe_code(error))
        save_result(root, entry)
        print(json.dumps(entry, sort_keys=True))
        return 0 if entry["status"] == "compared" else 1


def main():
    try:
        return run()
    except Exception as error:
        print(json.dumps(dict(status="blocked", reason=safe_code(error)), sort_keys=True))
        return 1


if __name__ == "__main__":
    sys.exit(main())
