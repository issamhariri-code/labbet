"""Frozen diagnostic intervals, never price tolerances or automatic approval."""
from datetime import date
from fractions import Fraction
from review.msft_reference_final_check import compare_controls

POLICY = {
    "version": "ref01-msft-diagnosis-v1",
    "use_scope": "MSFT order-free price-rule and indicator validation; no performance or paper approval",
    "absolute_price_usd_edges": ["0", "0.000001", "0.0001", "0.01", "0.1", "1"],
    "relative_price_bps_edges": ["0", "0.01", "0.1", "1", "10", "100"],
    "relative_volume_percent_edges": ["0", "0.01", "0.1", "1", "5", "10", "25"],
    "relative_denominator": "twelve",
    "zero_volume_denominator": "undefined",
    "retention": "interval counts and date/field/direction/interval only; no source values or exact deltas/ratios",
    "intervals_are_acceptance_thresholds": False,
    "human_final_decision_required": True,
    "automatic_retries_or_followup_fetches": False,
}
DEFINITION_KEYS = {"raw_basis", "session_and_auction", "trade_filters", "historical_volume", "precision", "historical_visibility"}


def validate_design(policy, definitions, prior):
    if policy != POLICY:
        raise ValueError("diagnostic_policy_changed")
    if (type(definitions) is not dict or set(definitions) != {"version", "instrument", "sources"}
            or definitions["version"] != "ref01-msft-definitions-v1" or definitions["instrument"] != "XNAS:MSFT"
            or set(definitions["sources"]) != {"twelve", "sip"}):
        raise ValueError("source_definitions_changed")
    for entries in definitions["sources"].values():
        if set(entries) != DEFINITION_KEYS:
            raise ValueError("source_definitions_changed")
        for entry in entries.values():
            if (type(entry) is not dict or set(entry) != {"status", "statement", "evidence"}
                    or entry["status"] not in ("documented_claim", "request_parameter_only", "unknown")
                    or not all(type(entry[k]) is str and entry[k].strip() for k in ("statement", "evidence"))):
                raise ValueError("source_definitions_changed")
    result = prior.get("result", {})
    if (prior.get("symbol") != "MSFT" or prior.get("status") != "compared"
            or result.get("control_dates") != 50 or result.get("price_fields") != 200
            or prior.get("sip_requests") != 2 or len(prior.get("sip_hashes", [])) != 2
            or result.get("equal_price_fields", -1) + result.get("different_price_fields", -1) != 200):
        raise ValueError("prior_comparison_changed")


def interval(value, edges):
    """Disjoint [0], (previous, edge], overflow. Fraction preserves all digits."""
    if value is None:
        return "undefined"
    if value < 0:
        raise ValueError("negative_magnitude")
    for i, edge in enumerate(edges):
        if value <= Fraction(edge):
            return "zero" if i == 0 else "gt_" + edges[i-1] + "_le_" + edge
    return "gt_" + edges[-1]


def diagnose(sessions, selected, ex_dates, twelve, sip):
    summary = compare_controls(sessions, selected, ex_dates, twelve, sip)
    indices = {d: i for i, d in enumerate(sessions)}
    groups = {name: {} for name in ("price_usd", "price_bps", "volume_percent")}
    detail = []
    population = {k: {"price_fields": 0, "different_price_fields": 0, "volume_fields": 0,
                      "different_volume_fields": 0} for k in ("warmup", "evaluation", "ex_date", "other_date")}
    for day in selected:
        left, right = twelve[indices[day]], sip[indices[day]]
        labels = ("warmup" if day <= date(2021, 12, 10) else "evaluation",
                  "ex_date" if day in ex_dates else "other_date")
        for index, field in enumerate(("open", "high", "low", "close", "volume"), 1):
            delta = abs(Fraction(right[index]) - Fraction(left[index]))
            relative = None if left[index] == 0 else delta / Fraction(left[index])
            if field == "volume":
                values = {"volume_percent": interval(None if relative is None else relative * 100,
                                                     POLICY["relative_volume_percent_edges"])}
            else:
                values = {"price_usd": interval(delta, POLICY["absolute_price_usd_edges"]),
                          "price_bps": interval(relative * 10000, POLICY["relative_price_bps_edges"])}
            for name, bucket in values.items():
                groups[name][bucket] = groups[name].get(bucket, 0) + 1
            for label in labels:
                prefix = "volume" if field == "volume" else "price"
                population[label][prefix + "_fields"] += 1
                population[label]["different_" + prefix + "_fields"] += int(delta != 0)
            if delta or relative is None:
                detail.append(dict(date=day.isoformat(), field=field, intervals=values,
                    direction="equal" if not delta else "higher" if right[index] > left[index] else "lower"))
    summary["diagnosis"] = dict(version=POLICY["version"], histograms=groups, populations=population,
        differing_or_undefined_fields=detail, intervals_are_acceptance_thresholds=False,
        cause="not_established_by_magnitude_alone", raw_values_retained=False)
    summary["decision_packet"] = dict(use_scope=POLICY["use_scope"],
        human_decision="required: approved, approved_with_explicit_limits, or not_approved_for_named_use",
        blocking_questions=["Are price differences explained or acceptable for the explicitly named use?",
            "Are volume definitions compatible with any proposed volume rule?",
            "Are remaining basis, identity and historical visibility limits explicitly handled?"],
        unresolved_use_relevant_differences="block financial approval; a negative decision can close REF-01",
        automatic_followup_fetch=False, paper_approved=False)
    return summary
