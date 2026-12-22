"""Explicit reviewed access gate; no network or credential reads."""
from datetime import date

def require_access(review, today):
    required = {"approved", "reviewed_on", "valid_until", "account", "purpose",
                "identity_reference", "rights_reference", "quota_reference",
                "sip_max_requests", "out_of_pocket_usd"}
    if type(review) is not dict or set(review) != required:
        raise ValueError("access_schema")
    if (review["approved"] is not True or review["reviewed_on"] != today.isoformat()
            or review["valid_until"] != today.isoformat()
            or review["account"] != "alpaca-paper-personal"
            or review["purpose"] != "private-memory-comparison"
            or type(review["out_of_pocket_usd"]) is not int
            or review["out_of_pocket_usd"] != 0
            or type(review["sip_max_requests"]) is not int
            or not 1 <= review["sip_max_requests"] <= 3):
        raise ValueError("access_not_approved")
    for field in ("identity_reference", "rights_reference", "quota_reference"):
        if type(review[field]) is not str or not review[field].strip():
            raise ValueError("access_evidence_missing")
    return review["sip_max_requests"]
