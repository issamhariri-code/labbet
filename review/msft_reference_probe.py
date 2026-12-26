"""MSFT audit validation. Returns counts, never source prices or trading decisions."""
from datetime import date
from hashlib import sha256
import json
from types import SimpleNamespace

from api_contracts import ApiFailure
from api_price_precision import PRECISE_SCHEMA
from api_twelve_daily import read_daily_values, require_daily_success
from api_twelve_query import TwelveListing


REQUEST = dict(symbol="MSFT", exchange="NASDAQ", mic_code="XNGS", type="Common Stock",
               interval="1day", format="JSON", order="desc", outputsize="1507",
               adjust="none", start_date="2020-12-10", end_date="2026-12-10T23:59:59")
APPROVALS = ("approved_for_fetch", "account_review", "rights_review", "quota_checked",
             "synthetic_tests_reviewed", "docker_tests_reviewed", "runner_code_bound")
QUALITY = dict(actual_price_basis="not_verified_by_adjust_none_alone",
               independent_source_comparison="not_tested", corporate_action_completeness="not_tested",
               historical_point_in_time_availability="not_tested",
               strategy_and_portfolio_risk="not_tested", paper_readiness="not_assessed")


def checked_calendar(plan, raw_calendar, today):
    """Check a reviewed one-symbol design before any ledger or credential access."""
    expected = dict(version="ref01-msft-fetch-control-v1", instrument="XNAS:MSFT",
                    source_id="twelve-basic-pilot", account_ref="twelve-personal-basic",
                    quota_scope="twelve-personal-basic",
                    endpoint="https://api.twelvedata.com/time_series", price_schema=PRECISE_SCHEMA)
    if type(plan) is not dict or any(plan.get(k) != v for k, v in expected.items()):
        raise ValueError("profile_mismatch")
    if plan.get("request") != REQUEST:
        raise ValueError("request_changed")
    for key, value in (("max_twelve_requests", 1), ("max_twelve_credits", 1),
                       ("max_sip_requests", 0), ("max_retries", 0), ("max_spend_usd", 0)):
        if type(plan.get(key)) is not int or plan[key] != value:
            raise ValueError("budget_changed")
    approval = plan.get("approval")
    if (type(approval) is not dict or any(approval.get(k) is not True for k in APPROVALS)
            or approval.get("valid_on_utc") != today):
        raise ValueError("review_required_or_expired")
    if sha256(raw_calendar).hexdigest() != plan.get("calendar_plan_sha256"):
        raise ValueError("calendar_changed")
    calendar = json.loads(raw_calendar)
    if (calendar.get("version") != "ref01-msft-calendar-v1"
            or calendar.get("purpose") != "reference_history_input_validation"
            or calendar.get("instrument") != "XNAS:MSFT"
            or calendar.get("currency") != "USD" or calendar.get("basis") != "raw"
            or calendar.get("timezone") != "America/New_York"):
        raise ValueError("calendar_identity_changed")
    values = calendar.get("sessions")
    if type(values) is not list or any(type(v) is not str for v in values):
        raise ValueError("calendar_sessions_changed")
    sessions = tuple(date.fromisoformat(v) for v in values)
    if (list(map(date.isoformat, sessions)) != values or len(sessions) != 1507
            or tuple(sorted(set(sessions))) != sessions
            or (sessions[0], sessions[252], sessions[253], sessions[-1]) !=
               (date(2020, 12, 10), date(2021, 12, 10), date(2021, 12, 13), date(2026, 12, 10))):
        raise ValueError("calendar_sessions_changed")
    for key, first, last, count in (("warmup", "2020-12-10", "2021-12-10", 253),
                                    ("evaluation", "2021-12-13", "2026-12-10", 1254)):
        if calendar.get(key) != {"from": first, "through": last, "sessions": count}:
            raise ValueError("period_changed")
    if calendar.get("total_sessions") != 1507:
        raise ValueError("period_changed")
    return sessions


def assess(document, sessions, warmup=253):
    if (type(sessions) is not tuple or not sessions
            or any(type(d) is not date for d in sessions)
            or tuple(sorted(set(sessions))) != sessions
            or type(warmup) is not int or not 0 <= warmup < len(sessions)):
        raise ApiFailure("invalid_reference_design")
    require_daily_success(document)
    contract = SimpleNamespace(symbol="MSFT", currency="USD", timezone="America/New_York",
                               schema_version=PRECISE_SCHEMA)
    _, rows = read_daily_values(document, contract, TwelveListing("XNAS:MSFT", "XNGS"),
                                sessions, adjustment="none")
    rows = tuple(sorted(rows, key=lambda row: row[1]))
    activity = {}
    for name, group in (("warmup", rows[:warmup]), ("evaluation", rows[warmup:])):
        activity[name] = dict(sessions=len(group), zero_volume=sum(row[6] == 0 for row in group),
                              zero_range=sum(row[3] == row[4] for row in group))
    needs_review = any(v["zero_volume"] or v["zero_range"] for v in activity.values())
    return dict(symbol="MSFT", status="contract_validated", required=len(sessions),
                validated=len(rows), price_fields_validated=4 * len(rows),
                volume_fields_validated=len(rows), warmup_sessions=warmup,
                evaluation_sessions=len(rows) - warmup, activity=activity,
                activity_status="review_required" if needs_review else "no_zero_activity_flags",
                quality=dict(QUALITY), reference_ready=False)
