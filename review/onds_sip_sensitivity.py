"""Network-free paired replay harness. Does not manufacture strategy inputs."""
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
import json
import re

from review.onds_sip_compare import compare

PARTS = ("signals", "calibration", "decisions")
FIELDS = ("open", "high", "low", "close")
VERSION = "onds-eight-field-sensitivity-v1"


def locked_findings(raw, expected_sha256):
    if sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("diagnostic_changed")
    doc = json.loads(raw)
    if (doc.get("status") != "diagnosed"
            or doc.get("baseline_same_response_hashes") is not True
            or doc["result"]["summary"]["sessions"] != 1507):
        raise ValueError("diagnostic_unbound")
    findings = doc["result"]["deviations"]
    if len(findings) != 8:
        raise ValueError("expected_eight_fields")
    return findings


def scenario(sessions, baseline, findings):
    """Substitute only signed SIP-minus-Twelve deltas; reject invalid hybrid bars."""
    compare(sessions, baseline, baseline)
    rows = [list(row) for row in baseline]
    positions = {day.isoformat(): i for i, day in enumerate(sessions)}
    seen = set()
    with localcontext() as context:
        context.prec = 64
        for item in findings:
            key = (item["date"], item["field"])
            if key in seen or key[0] not in positions or key[1] not in FIELDS:
                raise ValueError("invalid_target")
            seen.add(key)
            delta = Decimal(item["sip_minus_twelve_usd"])
            if not delta.is_finite() or abs(delta) <= Decimal("0.01"):
                raise ValueError("invalid_delta")
            if abs(delta) != Decimal(item["absolute_difference_usd"]):
                raise ValueError("delta_mismatch")
            rows[positions[key[0]]][FIELDS.index(key[1]) + 1] += delta
    result = tuple(tuple(row) for row in rows)
    compare(sessions, result, result)
    return result


def _validate_replay(output):
    if type(output) is not dict or set(output) != set(PARTS):
        raise ValueError("replay_parts")
    for value in output.values():
        if type(value) is not dict or set(value) != {"status", "reason", "metrics"}:
            raise ValueError("replay_schema")
        if value["status"] not in ("tested", "not_tested") or type(value["reason"]) is not str:
            raise ValueError("replay_status")
        metrics = value["metrics"]
        if type(metrics) is not dict or any(type(k) is not str or not k for k in metrics):
            raise ValueError("replay_metrics")
        if value["status"] == "not_tested" and (metrics or not value["reason"]):
            raise ValueError("missing_input_reason")
        if value["status"] == "tested" and not metrics:
            raise ValueError("empty_test_is_not_evidence")
        if any(type(x) not in (int, bool, str, Fraction, type(None)) for x in metrics.values()):
            raise ValueError("exact_metrics_required")


def compare_replays(left, right):
    """Report changed keys and numeric deltas, never metric source values."""
    _validate_replay(left)
    _validate_replay(right)
    report = {}
    for part in PARTS:
        a, b = left[part], right[part]
        if a["status"] != "tested" or b["status"] != "tested":
            report[part] = {"status": "not_tested", "reason": "missing_replay_inputs",
                            "changed": []}
            continue
        if set(a["metrics"]) != set(b["metrics"]):
            raise ValueError("changed_denominator")
        changed = []
        for key in sorted(a["metrics"]):
            before, after = a["metrics"][key], b["metrics"][key]
            if type(before) != type(after):
                raise ValueError("changed_metric_type")
            if before != after:
                item = {"metric": key}
                if type(before) in (int, Fraction):
                    item["delta"] = str(Fraction(after) - Fraction(before))
                changed.append(item)
        report[part] = {"status": "affected" if changed else "unchanged",
                        "reason": "", "changed": changed}
    return report


def run_sensitivity(sessions, baseline, findings, replay, *,
                    expected_rules_sha256, observed_rules_sha256):
    """Replay must use the same frozen context, calendar and decision population.

    Callers bind evidence, calendar, source response, rule and context hashes.
    This harness is not a strategy adapter and must not be presented as one.
    """
    if (type(expected_rules_sha256) is not str or re.fullmatch(r"[a-f0-9]{64}", expected_rules_sha256) is None
            or expected_rules_sha256 != observed_rules_sha256):
        raise ValueError("rules_changed")
    if len(findings) != 8:
        raise ValueError("expected_eight_fields")
    baseline = tuple(tuple(row) for row in baseline)
    compare(sessions, baseline, baseline)
    before = replay(baseline)
    _validate_replay(before)
    cases = [("all_eight", findings)] + [
        (item["date"] + ":" + item["field"], [item]) for item in findings]
    reports = []
    for name, changes in cases:
        alternative = scenario(sessions, baseline, changes)
        after = replay(alternative)
        reports.append({"case": name, "parts": compare_replays(before, after)})
    all_statuses = [part["status"] for row in reports for part in row["parts"].values()]
    status = ("affected" if "affected" in all_statuses else
              "not_tested" if "not_tested" in all_statuses else "unchanged")
    return {"version": VERSION, "status": status, "sessions": len(sessions),
            "cases": reports, "paper_readiness_assessed": False}
