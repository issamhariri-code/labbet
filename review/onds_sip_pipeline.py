"""Network-free orchestration for a private ONDS comparison."""
from types import SimpleNamespace
from api_twelve_daily import read_daily_values, require_daily_success
from api_twelve_query import TwelveListing
from api_price_precision import PRECISE_SCHEMA
from review.onds_sip_pages import read_pages
from review.onds_sip_compare import compare
from review.onds_sip_diagnostic import diagnose


def compare_observations(sessions, twelve_doc, fetch_sip_page, max_pages, *, diagnostic=False):
    """Compare two complete in-memory observations; no I/O except injected fetch."""
    sessions = tuple(sessions)
    require_daily_success(twelve_doc)
    contract = SimpleNamespace(symbol="ONDS", currency="USD",
                               timezone="America/New_York",
                               schema_version=PRECISE_SCHEMA)
    _, twelve_rows = read_daily_values(twelve_doc, contract,
                                       TwelveListing("XNAS:ONDS", "XNCM"),
                                       sessions, adjustment="none")
    # The adapter returns newest first; compare in ascending session order.
    left = [tuple(row[1:]) for row in reversed(twelve_rows)]
    right = read_pages(fetch_sip_page, sessions, max_pages)
    return (diagnose if diagnostic else compare)(sessions, left, right)
