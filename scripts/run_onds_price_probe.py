"""One-credit, memory-only price sensitivity audit; no SIP or order calls."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.parse import urlencode

from api_pilot_read import read_audit_response, sync_directory, utc_now
from api_runtime import load_runtime
from api_twelve_daily import require_daily_success, read_daily_values
from api_twelve_query import TwelveListing
from api_price_precision import PRECISE_SCHEMA
from review.evaluation import history_horizon
from review.onds_sip_sensitivity import locked_findings
from review.onds_sip_price_probe import price_probe

ROOT=Path("/probe")
LEDGER=Path("/trial-state/quota.sqlite")


def parse_rows(doc, sessions):
    require_daily_success(doc)
    contract=SimpleNamespace(symbol="ONDS",currency="USD",
        timezone="America/New_York",schema_version=PRECISE_SCHEMA)
    _,rows=read_daily_values(doc,contract,TwelveListing("XNAS:ONDS","XNCM"),
                            sessions,adjustment="none")
    return tuple(tuple(row[1:]) for row in reversed(rows))


def run():
    os.umask(0o077)
    plan=json.loads((ROOT/"plan.json").read_text())
    today=datetime.now(timezone.utc).date().isoformat()
    if (plan["reviewed_on"]!=today or plan["valid_until"]!=today
            or plan["max_twelve_requests"]!=1 or plan["max_sip_requests"]!=0):
        raise ValueError("plan_expired")
    for name,digest in plan["rule_sha256"].items():
        if sha256((Path("/code")/name).read_bytes()).hexdigest()!=digest:
            raise ValueError("rules_changed")
    findings=locked_findings((ROOT/"diagnostic.json").read_bytes(),
                             plan["diagnostic_sha256"])
    horizon=history_horizon(Path("/calendar.json").read_bytes(),plan["calendar_sha256"])
    if len(horizon.sessions)!=1507 or horizon.warmup!=253:
        raise ValueError("calendar_changed")
    client,profile,_=load_runtime("ONDS",source_id="twelve-basic-pilot",
                                 expected_state_path=LEDGER)
    with closing(client.state),closing(client.credentials):
        now=utc_now(client)
        profile.assert_ready(today=now.date(),expected_environment="production")
        if (profile.account_ref!="twelve-personal-basic"
                or profile.quota_scope!="twelve-personal-basic"
                or profile.endpoint!="https://api.twelvedata.com/time_series"
                or profile.rights_review_date!=today or profile.review_due_date!=today
                or client.policy.max_attempts!=1):
            raise ValueError("profile_binding")
        client.state.register(profile)
        credential=client.credentials.snapshot(profile,client.wall())
        client.credentials.assert_active(credential,client.wall())
        with (ROOT/"started").open("x") as f:
            f.write(now.isoformat()); f.flush(); os.fsync(f.fileno())
        sync_directory(ROOT)
        entry={"status":"started","twelve":{}}
        try:
            params=dict(symbol="ONDS",exchange="NASDAQ",mic_code="XNCM",
                type="Common Stock",interval="1day",format="JSON",order="desc",
                outputsize="1507",adjust="none",start_date="2020-12-10",
                end_date="2026-12-10T23:59:59",apikey=credential.secret)
            rows=read_audit_response(client,profile,credential,
                origin="https://api.twelvedata.com",
                url=profile.endpoint+"?"+urlencode(params),
                deadline=client.monotonic()+client.policy.total_seconds,checked_at=now,
                entry=entry["twelve"],parse=lambda doc,_:parse_rows(doc,horizon.sessions))
            if entry["twelve"]["response_sha256"]!=plan["baseline_twelve_sha256"]:
                entry["status"]="blocked_source_changed"
            else:
                entry["result"]=price_probe(horizon.sessions,rows,findings,horizon.warmup)
                entry["status"]="observed"
        except Exception:
            entry["status"]="stopped_requires_review"
        with (ROOT/"result.json").open("x") as f:
            json.dump(entry,f,sort_keys=True); f.flush(); os.fsync(f.fileno())
        sync_directory(ROOT)
        print(json.dumps(entry,sort_keys=True))
        return 0 if entry["status"]=="observed" else 1


if __name__=="__main__":
    try: sys.exit(run())
    except Exception:
        print('{"status":"blocked","reason":"local_preflight_or_prior_attempt"}')
        sys.exit(1)
