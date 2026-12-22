"""Bounded price-difference report, without either source's prices."""
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
import json

from review.onds_sip_compare import compare


def bind_baseline(raw, expected_hash):
    if (type(expected_hash) is not str or len(expected_hash) != 64
            or sha256(raw).hexdigest() != expected_hash):
        raise ValueError("baseline_changed")
    doc = json.loads(raw)
    if (doc.get("status") != "observed" or doc["result"]["sessions"] != 1507
            or doc["result"]["price_fields_over_one_cent"] != 8
            or doc.get("sip_requests") != 2 or len(doc["sip_hashes"]) != 2):
        raise ValueError("baseline_invalid")
    return doc


def diagnose(sessions, twelve, sip):
    summary = compare(sessions, twelve, sip)
    count = summary["price_fields_over_one_cent"]
    if count > 32:
        # Keep the fixed denominator and count; never publish a truncated list.
        return {"summary": summary, "status": "diagnostic_limit_exceeded",
                "deviations": [], "expected_count_matches": False}
    deviations = []
    with localcontext() as context:
        context.prec = 64
        for day, left, right in zip(sessions, twelve, sip, strict=True):
            for index, field in enumerate(("open", "high", "low", "close"), 1):
                delta = Fraction(right[index]) - Fraction(left[index])
                if abs(delta) > Fraction(1, 100):
                    exact = Decimal(delta.numerator) / Decimal(delta.denominator)
                    deviations.append({"date": day.isoformat(), "field": field,
                        "sip_minus_twelve_usd": format(exact, "f"),
                        "absolute_difference_usd": format(abs(exact), "f")})
    return {"summary": summary, "status": "diagnosed", "deviations": deviations,
            "expected_count_matches": count == 8}
