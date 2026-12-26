"""One MSFT audit request through the existing ledger; no orders or raw-price storage."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from api_pilot_read import read_audit_response, sync_directory, utc_now
from api_contracts import ApiFailure
from api_profiles import ProfileError
from api_state import StateRejected
from api_runtime import load_runtime
from review.msft_reference_probe import REQUEST, assess, checked_calendar

ROOT = Path("/probe")
CODE = Path("/code")
LEDGER = Path("/trial-state/quota.sqlite")


def code_bindings(code_root):
    paths = ["review/msft_reference_probe.py", "scripts/run_msft_reference_probe.py"]
    paths += sorted(str(p.relative_to(code_root)) for p in (code_root / "ingestion").glob("api_*.py"))
    if "ingestion/api_pilot_read.py" not in paths or "ingestion/api_runtime.py" not in paths:
        raise ValueError("runtime_code_missing")
    return {name: sha256((code_root / name).read_bytes()).hexdigest() for name in paths}


def load_checked_inputs(root, code_root, today):
    raw_plan = (root / "fetch-control-profile.json").read_bytes()
    plan = json.loads(raw_plan)
    sessions = checked_calendar(plan, (root / "calendar-plan.json").read_bytes(), today)
    if plan.get("rule_sha256") != code_bindings(code_root):
        raise ValueError("code_changed")
    if plan.get("runtime_config_sha256") != sha256((root / "config.json").read_bytes()).hexdigest():
        raise ValueError("runtime_config_changed")
    if plan.get("ledger_container_path") != str(LEDGER):
        raise ValueError("ledger_binding_changed")
    if any((root / name).exists() for name in ("started", "result.json", "result.json.part")):
        raise ValueError("prior_attempt_requires_review")
    return plan, sessions, sha256(raw_plan).hexdigest()


def save_result(root, entry):
    temp = root / "result.json.part"
    with temp.open("x", encoding="utf-8") as handle:
        json.dump(entry, handle, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    # Exclusive publication also prevents replacing an existing result after an interruption.
    os.link(temp, root / "result.json")
    temp.unlink()
    sync_directory(root)


def run(root=ROOT, code_root=CODE):
    os.umask(0o077)
    today = datetime.now(timezone.utc).date().isoformat()
    plan, sessions, plan_digest = load_checked_inputs(root, code_root, today)
    client, profile, contract = load_runtime("MSFT", source_id=plan["source_id"],
                                             expected_state_path=LEDGER)
    with closing(client.state), closing(client.credentials):
        now = utc_now(client)
        profile.assert_ready(today=now.date(), expected_environment="production")
        if (now.date().isoformat() != today or profile.account_ref != plan["account_ref"]
                or profile.quota_scope != plan["quota_scope"] or profile.endpoint != plan["endpoint"]
                or profile.rights_review_date != today or profile.review_due_date != today
                or client.policy.max_attempts != 1 or contract.symbol != "MSFT"
                or contract.instrument_id != "XNAS:MSFT" or contract.schema_version != plan["price_schema"]):
            raise ValueError("profile_binding_changed")
        client.state.register(profile)
        credential = client.credentials.snapshot(profile, client.wall())
        client.credentials.assert_active(credential, client.wall())
        if sha256((root / "fetch-control-profile.json").read_bytes()).hexdigest() != plan_digest:
            raise ValueError("profile_changed_before_start")
        with (root / "started").open("x", encoding="utf-8") as handle:
            handle.write(now.isoformat())
            handle.flush()
            os.fsync(handle.fileno())
        sync_directory(root)
        entry = dict(status="started", symbol="MSFT", source_id=plan["source_id"],
                     plan_sha256=plan_digest,
                     calendar_plan_sha256=plan["calendar_plan_sha256"], twelve={})
        try:
            from urllib.parse import urlencode
            url = profile.endpoint + "?" + urlencode(dict(REQUEST, apikey=credential.secret))
            result = read_audit_response(client, profile, credential,
                origin="https://api.twelvedata.com", url=url,
                deadline=client.monotonic() + client.policy.total_seconds, checked_at=now,
                entry=entry["twelve"], parse=lambda doc, _: assess(doc, sessions, 253))
            entry.update(status="contract_validated", result=result)
        except Exception as error:
            # Only known local category identifiers may enter the receipt; never exception text.
            code = getattr(error, "code", "stopped_requires_review")
            safe_codes = {"authentication", "permission", "quota", "deadline", "clock_rollback",
                          "rate_limited", "source_metadata_mismatch", "price_basis_mismatch",
                          "incomplete_series", "request_sessions_mismatch", "invalid_price",
                          "invalid_volume", "invalid_ohlcv", "invalid_daily_response",
                          "provider_request", "provider_error", "symbol_unavailable",
                          "network", "dns", "timeout", "truncated"}
            safe = code if (isinstance(error, (ApiFailure, ProfileError, StateRejected))
                            and type(code) is str and code in safe_codes) else "stopped_requires_review"
            entry.update(status="stopped_requires_review", code=safe)
        save_result(root, entry)
        print(json.dumps(entry, sort_keys=True))
        return 0 if entry["status"] == "contract_validated" else 1


def main():
    try:
        return run()
    except Exception:
        print('{"status":"blocked","reason":"local_preflight_or_prior_attempt"}')
        return 1


if __name__ == "__main__":
    sys.exit(main())
