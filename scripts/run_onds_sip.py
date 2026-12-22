"""Private in-memory audit entry point. No raw market data is persisted."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import http.client
import json
import multiprocessing
import os
from pathlib import Path
import ssl
import sys
from urllib.parse import urlencode

from api_contracts import ApiFailure
from api_pilot_read import read_audit_response, sync_directory, utc_now
from api_runtime import load_runtime
from api_profiles import ProfileError
from api_state import StateRejected
from review.evaluation import history_horizon
from review.onds_sip_access import require_access
from review.onds_sip_diagnostic import bind_baseline
from review.onds_sip_pages import decode_page
from review.onds_sip_pipeline import compare_observations

ROOT = Path("/probe")
LEDGER = Path("/trial-state/quota.sqlite")
CALENDAR_HASH = os.environ.get("LABBET_CALENDAR_SHA256", "")


def sip_worker(pipe, target, key, secret):
    connection = None
    try:
        connection = http.client.HTTPSConnection("data.alpaca.markets", timeout=15,
                                                 context=ssl.create_default_context())
        connection.request("GET", target, headers={
            "APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret,
            "Accept": "application/json", "Accept-Encoding": "identity"})
        response = connection.getresponse()
        if response.status != 200:
            pipe.send(("error", "sip_http_rejected"))
            return
        if response.getheader("Content-Encoding", "identity") != "identity":
            raise ValueError()
        if response.getheader("Content-Type", "").split(";")[0] != "application/json":
            raise ValueError()
        body = response.read(2_000_001)
        if len(body) > 2_000_000:
            raise ValueError()
        pipe.send(("ok", body))
    except BaseException:
        pipe.send(("error", "sip_transport_rejected"))
    finally:
        if connection is not None:
            connection.close()
        pipe.close()


def sip_read(target, key, secret):
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe(duplex=False)
    worker = context.Process(target=sip_worker, args=(child, target, key, secret))
    worker.start()
    child.close()
    try:
        if not parent.poll(25):
            raise ValueError("sip_deadline")
        kind, data = parent.recv()
        if kind != "ok":
            raise ValueError("sip_request_failed")
        return data
    finally:
        if worker.is_alive():
            worker.terminate()
        worker.join(timeout=3)
        if worker.is_alive():
            worker.kill()
            worker.join()
        parent.close()


def credentials():
    selected = json.loads(sys.stdin.read(4096))
    if (type(selected) is not dict or set(selected) !=
            {"APCA_API_KEY_ID", "APCA_API_SECRET_KEY"}
            or any(type(v) is not str or not v or not v.isascii()
                   or any(ord(c) <= 32 or ord(c) >= 127 for c in v)
                   for v in selected.values())):
        raise ValueError("paper_credentials_missing")
    return selected["APCA_API_KEY_ID"], selected["APCA_API_SECRET_KEY"]


def run():
    os.umask(0o077)
    diagnostic = os.environ.get("LABBET_ONDS_DIAGNOSTIC") == "1"
    baseline = None
    if diagnostic:
        baseline = bind_baseline((ROOT / "baseline.json").read_bytes(),
                                  os.environ.get("LABBET_ONDS_BASELINE_SHA256", ""))
    today = datetime.now(timezone.utc).date()
    review = json.loads((ROOT / "access.json").read_text())
    max_requests = require_access(review, today)
    horizon = history_horizon(Path("/calendar.json").read_bytes(), CALENDAR_HASH)
    if (len(horizon.sessions) != 1507 or horizon.warmup != 253
            or str(horizon.sessions[0]) != "2020-12-10"
            or str(horizon.sessions[-1]) != "2026-12-10"):
        raise ValueError("calendar_mismatch")
    key, secret = credentials()
    client, profile, _ = load_runtime("ONDS", source_id="twelve-basic-pilot",
                                      expected_state_path=LEDGER)
    with closing(client.state), closing(client.credentials):
        now = utc_now(client)
        profile.assert_ready(today=today, expected_environment="production")
        if (profile.account_ref != "twelve-personal-basic"
                or profile.quota_scope != "twelve-personal-basic"
                or profile.endpoint != "https://api.twelvedata.com/time_series"
                or profile.rights_review_date != str(today)
                or profile.review_due_date != str(today)
                or client.policy.max_attempts != 1):
            raise ValueError("twelve_binding")
        client.state.register(profile)
        credential = client.credentials.snapshot(profile, client.wall())
        client.credentials.assert_active(credential, client.wall())
        with (ROOT / "started").open("x") as handle:
            handle.write(now.isoformat())
            handle.flush()
            os.fsync(handle.fileno())
        sync_directory(ROOT)
        entry = {"twelve": {}, "sip_requests": 0, "sip_hashes": []}
        try:
            params = dict(symbol="ONDS", exchange="NASDAQ", mic_code="XNCM",
                          type="Common Stock", interval="1day", format="JSON",
                          order="desc", outputsize="1507", adjust="none",
                          start_date="2020-12-10", end_date="2026-12-10T23:59:59")
            url = profile.endpoint + "?" + urlencode(dict(params, apikey=credential.secret))
            twelve = read_audit_response(client, profile, credential,
                origin="https://api.twelvedata.com", url=url,
                deadline=client.monotonic() + client.policy.total_seconds,
                checked_at=now, entry=entry["twelve"], parse=lambda doc, _: doc)
            def fetch(token):
                require_access(review, datetime.now(timezone.utc).date())
                if entry["sip_requests"] >= max_requests:
                    raise ValueError("sip_quota_limit")
                params = dict(timeframe="1Day", feed="sip", adjustment="raw",
                    currency="USD", asof="-", sort="asc", limit="1000",
                    start="2020-12-10T05:00:00Z", end="2026-12-11T04:59:59Z")
                if token is not None:
                    params["page_token"] = token
                # Durable count precedes every attempted GET; no retry.
                entry["sip_requests"] += 1
                claim = ROOT / ("sip-" + str(entry["sip_requests"]) + ".claim")
                with claim.open("x") as handle:
                    handle.write("reserved")
                    handle.flush()
                    os.fsync(handle.fileno())
                sync_directory(ROOT)
                body = sip_read("/v2/stocks/ONDS/bars?" + urlencode(params), key, secret)
                entry["sip_hashes"].append(sha256(body).hexdigest())
                return decode_page(body)
            entry["result"] = compare_observations(horizon.sessions, twelve, fetch, max_requests,
                                                   diagnostic=diagnostic)
            entry["status"] = "observed"
            if diagnostic:
                same = (entry["twelve"].get("response_sha256") ==
                        baseline["twelve"]["response_sha256"] and
                        entry["sip_hashes"] == baseline["sip_hashes"])
                entry["baseline_same_response_hashes"] = same
                entry["baseline_sha256"] = os.environ["LABBET_ONDS_BASELINE_SHA256"]
                entry["status"] = ("diagnosed" if same else "diagnosed_new_observation")
                if entry["result"]["status"] != "diagnosed":
                    entry["status"] = "diagnostic_limit_exceeded"
        except Exception:
            entry["status"] = "stopped_requires_review"
        with (ROOT / "result.json").open("x") as handle:
            json.dump(entry, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        sync_directory(ROOT)
        print(json.dumps(entry, sort_keys=True))
        return 0 if entry["status"] in ("observed", "diagnosed", "diagnosed_new_observation") else 1


if __name__ == "__main__":
    try:
        sys.exit(run())
    except Exception:
        print('{"status":"blocked","reason":"local_preflight_or_prior_attempt"}')
        sys.exit(1)
