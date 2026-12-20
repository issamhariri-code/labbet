"""Single-attempt, date-only Twelve coverage audit; requires a reviewed local profile."""
from contextlib import closing
from datetime import datetime, timezone
import re
import json
import os
from pathlib import Path
from urllib.parse import urlencode

from api_contracts import ApiFailure
from api_pilot_read import read_audit_response, sync_directory, utc_now
from api_profiles import ProfileError
from api_runtime import load_runtime
from api_state import StateRejected
from evaluation import history_horizon
from five_year_coverage import LISTINGS, assess

ROOT = Path("/coverage")
CALENDAR = Path("/calendar.json")
CALENDAR_SHA256 = os.environ.get("LABBET_CALENDAR_SHA256", "")
ORIGIN = "https://api.twelvedata.com"
SOURCE = "twelve-basic-pilot"
SCOPE = "twelve-personal-basic"
LEDGER = Path("/trial-state/quota.sqlite")


def checked_plan():
    if not re.fullmatch(r"[a-f0-9]{64}", CALENDAR_SHA256):
        raise ValueError("calendar_digest_missing")
    data = CALENDAR.read_bytes()
    horizon = history_horizon(data, CALENDAR_SHA256)
    if (len(horizon.sessions) != 1507 or horizon.warmup != 253
            or horizon.sessions[0].isoformat() != "2020-12-10"
            or horizon.evaluation_days[0].isoformat() != "2021-12-13"
            or horizon.sessions[-1].isoformat() != "2026-12-10"):
        raise ValueError("calendar_mismatch")
    return horizon


def request_parameters(symbol):
    exchange, mic, kind = LISTINGS[symbol]
    return dict(symbol=symbol, exchange=exchange, mic_code=mic, type=kind,
                interval="1day", format="JSON", order="desc", outputsize="1507",
                start_date="2020-12-10", end_date="2026-12-10T23:59:59", adjust="none")


def save_receipt(symbol, result):
    path = ROOT / (symbol + ".json")
    tmp = ROOT / (symbol + ".json.part")
    with tmp.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    sync_directory(ROOT)


def run():
    os.umask(0o077)
    if not ROOT.is_dir() or not LEDGER.is_file():
        raise ValueError("required_state_missing")
    horizon = checked_plan()
    client, profile, _ = load_runtime("ONDS", source_id=SOURCE, expected_state_path=LEDGER)
    with closing(client.state), closing(client.credentials):
        now = utc_now(client)
        profile.assert_ready(today=now.date(), expected_environment="production")
        if (profile.account_ref != SCOPE or profile.quota_scope != SCOPE
                or profile.endpoint != ORIGIN + "/time_series"
                or client.policy.max_attempts != 1
                or profile.rights_review_date != now.date().isoformat()
                or profile.review_due_date != now.date().isoformat()):
            raise ValueError("profile_binding_mismatch")
        client.state.register(profile)
        credential = client.credentials.snapshot(profile, client.wall())
        client.credentials.assert_active(credential, client.wall())
        for symbol in LISTINGS:
            claim = ROOT / (symbol + ".claim")
            if claim.exists():
                raise ValueError("prior_attempt_requires_review")
            params = request_parameters(symbol)
            url = profile.endpoint + "?" + urlencode(dict(params, apikey=credential.secret))
            entry = {"symbol": symbol, "credit_reserved": False, "request_started": False}
            with claim.open("x", encoding="utf-8") as handle:
                handle.write(datetime.now(timezone.utc).isoformat())
                handle.flush()
                os.fsync(handle.fileno())
            sync_directory(ROOT)
            try:
                received = utc_now(client)
                result = read_audit_response(
                    client, profile, credential, origin=ORIGIN, url=url,
                    deadline=client.monotonic() + client.policy.total_seconds,
                    checked_at=received, entry=entry,
                    parse=lambda doc, at: assess(doc, symbol, horizon.sessions))
                entry.update(status="observed", result=result)
            except (ApiFailure, ProfileError, StateRejected) as error:
                entry.update(status="stopped", code=getattr(error, "code", "state_rejected"))
                save_receipt(symbol, entry)
                print(json.dumps(entry, sort_keys=True))
                return 1
            save_receipt(symbol, entry)
            print(json.dumps({"symbol": symbol, "status": "observed",
                              "present": result["present"], "required": result["required"],
                              "missing": len(result["missing"])}, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(run())
    except (ValueError, OSError, ApiFailure, ProfileError, StateRejected):
        print('{"status":"blocked","reason":"local_preflight_or_state"}')
        raise SystemExit(1)
