"""Offline issuer cash/split controls. This does not certify market-price accuracy."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from hashlib import sha256
from html.parser import HTMLParser
from io import BytesIO
import json
from pathlib import Path
import re
import sys
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from strategies.split_basis import CashDistribution

START = date(2020, 12, 10)
WARMUP_END = date(2021, 12, 10)
END = date(2026, 12, 10)
INSTRUMENT = "XNAS:MSFT"
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
SHEETS = ("Quarterly Dividend", "Yearly Dividend", "Special Dividend")
HEADERS = ("Dividend Period", "Amount", "Announcement Date", "Ex-Dividend Date", "Record Date", "Payable Date")


def _day(value):
    if type(value) is not str:
        raise ValueError("invalid_action_date")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("invalid_action_date")
    return parsed


def _excel_day(value):
    if not re.fullmatch(r"[0-9]{1,6}", value):
        raise ValueError("unsupported_excel_date")
    return (date(1899, 12, 30) + timedelta(days=int(value))).isoformat()


def _source_amount(value, *, cents_format):
    if not cents_format or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        raise ValueError("unsupported_dividend_amount")
    raw = Decimal(value)
    if not raw.is_finite() or not 0 < raw < 10000:
        raise ValueError("invalid_dividend_amount")
    cents = raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    # Excel numbers are binary64. Accept a display-cent value only when its
    # binary64 value is identical, not merely within an invented tolerance.
    if float(raw) != float(cents) or cents <= 0:
        raise ValueError("fractional_cent_requires_review")
    return format(cents, ".2f"), raw != cents


def _event(item):
    keys = {"kind", "currency", "amount", "announced", "ex_date", "record_date", "payable_date"}
    if type(item) is not dict or set(item) != keys:
        raise ValueError("invalid_cash_event")
    if item["kind"] != "cash_dividend" or item["currency"] != "USD":
        raise ValueError("wrong_cash_identity")
    if type(item["amount"]) is not str or not re.fullmatch(r"[0-9]+\.[0-9]{2}", item["amount"]):
        raise ValueError("invalid_dividend_amount")
    days = [_day(item[k]) for k in ("announced", "ex_date", "record_date", "payable_date")]
    if days != sorted(days):
        raise ValueError("action_date_order")
    CashDistribution(days[1], Decimal(item["amount"]), "issuer-ex-date:" + item["ex_date"])
    return dict(item)


def issuer_dividends(raw):
    """Parse all three reviewed issuer sheets; preserve their separate date meanings."""
    if len(raw) > 2_000_000:
        raise ValueError("source_too_large")
    with ZipFile(BytesIO(raw)) as archive:
        entries = archive.infolist()
        if len(entries) > 100 or sum(e.file_size for e in entries) > 8_000_000:
            raise ValueError("expanded_source_too_large")
        book = ET.fromstring(archive.read("xl/workbook.xml"))
        properties = book.find("m:workbookPr", NS)
        if properties is not None and properties.get("date1904", "0") not in ("0", "false"):
            raise ValueError("unsupported_excel_epoch")
        sheets = book.find("m:sheets", NS)
        if sheets is None or tuple(s.get("name") for s in sheets) != SHEETS:
            raise ValueError("issuer_sheet_layout_changed")
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            strings = ["".join(si.itertext()) for si in ET.fromstring(
                archive.read("xl/sharedStrings.xml")).findall("m:si", NS)]
        styles = ET.fromstring(archive.read("xl/styles.xml"))
        formats = {int(x.get("numFmtId")): x.get("formatCode", "")
                   for x in styles.findall("m:numFmts/m:numFmt", NS)}
        xfs = styles.find("m:cellXfs", NS)
        events, all_ex_dates, normalized = [], [], 0
        for index, name in enumerate(SHEETS, 1):
            declared = list(sheets)[index - 1]
            if declared.get("sheetId") != str(index):
                raise ValueError("issuer_sheet_layout_changed")
            rows = ET.fromstring(archive.read(f"xl/worksheets/sheet{index}.xml")).findall("m:sheetData/m:row", NS)
            if not rows:
                raise ValueError("issuer_sheet_empty")
            for row_index, row in enumerate(rows):
                values, cell_styles = {}, {}
                for cell in row.findall("m:c", NS):
                    address = cell.get("r", "")
                    match = re.fullmatch(r"([A-F])[0-9]+", address)
                    if not match or match[1] in values:
                        raise ValueError("issuer_cell_layout_changed")
                    value = cell.find("m:v", NS)
                    text = value.text if value is not None and value.text is not None else ""
                    if cell.get("t") == "s":
                        text = strings[int(text)]
                    elif cell.get("t") == "inlineStr":
                        text = "".join(cell.find("m:is", NS).itertext())
                    elif cell.get("t") not in (None, "n"):
                        raise ValueError("issuer_cell_type_changed")
                    values[match[1]] = text
                    cell_styles[match[1]] = int(cell.get("s", "0"))
                if row_index == 0:
                    if tuple(values.get(k) for k in "ABCDEF") != HEADERS:
                        raise ValueError("issuer_headers_changed")
                    continue
                if not any(values.values()):
                    continue
                if set(values) != set("ABCDEF") or not all(values.values()):
                    raise ValueError("incomplete_issuer_row")
                dates = {key: _excel_day(values[col]) for key, col in
                         (("announced", "C"), ("ex_date", "D"), ("record_date", "E"), ("payable_date", "F"))}
                ex_date = _day(dates["ex_date"])
                all_ex_dates.append(ex_date)
                if not START <= ex_date <= END:
                    continue
                style = list(xfs)[cell_styles["B"]]
                number_format = formats.get(int(style.get("numFmtId", "0")), "")
                cents_format = ("$" in number_format and "%" not in number_format
                                and bool(re.search(r"\.00(?![0#])", number_format)))
                amount, changed = _source_amount(values["B"], cents_format=cents_format)
                event = _event(dict(kind="cash_dividend", currency="USD", amount=amount, **dates))
                events.append(event)
                normalized += int(changed)
        events.sort(key=lambda e: e["ex_date"])
        if not all_ex_dates or min(all_ex_dates) >= START or max(all_ex_dates) <= END:
            raise ValueError("issuer_history_does_not_bracket_period")
        selected = tuple(events)
        if len({e["ex_date"] for e in selected}) != len(selected):
            raise ValueError("duplicate_issuer_event")
        return selected, normalized


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def latest_split(raw):
    if len(raw) > 2_000_000:
        raise ValueError("source_too_large")
    parser = _Text(); parser.feed(raw.decode("utf-8"))
    text = " ".join(" ".join(parser.parts).split())
    pattern = (r"The most recent split was a 2-for-1 common stock split announced on January 16, 2003\. "
               r"The stock traded at the new split price on February 18, 2003\.")
    if not re.search(pattern, text):
        raise ValueError("latest_split_statement_requires_review")
    return date(2003, 2, 18)


def audit(manifest, calendar, dividends_raw, faq_raw):
    if (type(manifest) is not dict or manifest.get("version") != "ref01-msft-actions-basis-v1"
            or manifest.get("instrument") != INSTRUMENT or manifest.get("currency") != "USD"
            or manifest.get("from") != START.isoformat() or manifest.get("through") != END.isoformat()):
        raise ValueError("wrong_action_scope")
    observed = datetime.fromisoformat(manifest["observed_at"])
    if observed.utcoffset() is None or observed.date() < END:
        raise ValueError("retrospective_observation_required")
    if (manifest.get("historical_visibility") != "not_established"
            or manifest.get("basis_policy") != {"input_basis": "raw", "split_adjustment_passes": 0,
                "cash_treatment": "ex_date_reference_only", "cash_auto_credit": False, "total_return": False}
            or type(manifest["basis_policy"].get("split_adjustment_passes")) is not int
            or manifest["basis_policy"].get("cash_auto_credit") is not False
            or manifest["basis_policy"].get("total_return") is not False):
        raise ValueError("basis_policy_requires_review")
    if (calendar.get("instrument") != INSTRUMENT or calendar.get("version") != "ref01-msft-calendar-v1"
            or calendar.get("warmup", {}).get("sessions") != 253
            or calendar.get("evaluation", {}).get("sessions") != 1254):
        raise ValueError("calendar_binding_changed")
    sessions = tuple(_day(v) for v in calendar["sessions"])
    if (len(sessions) != 1507 or sessions != tuple(sorted(set(sessions)))
            or (sessions[0], sessions[252], sessions[253], sessions[-1]) !=
               (START, WARMUP_END, date(2021, 12, 13), END)):
        raise ValueError("calendar_binding_changed")
    for kind, raw in (("dividends", dividends_raw), ("split_statement", faq_raw)):
        if sha256(raw).hexdigest() != manifest["sources"][kind]["sha256"]:
            raise ValueError("issuer_source_changed")
    expected, normalized = issuer_dividends(dividends_raw)
    candidates = tuple(_event(e) for e in manifest["cash_events"])
    if (not candidates or len({e["ex_date"] for e in candidates}) != len(candidates)
            or candidates != tuple(sorted(candidates, key=lambda e: e["ex_date"]))):
        raise ValueError("duplicate_or_unordered_cash_events")
    if candidates != expected:
        raise ValueError("issuer_cash_schedule_mismatch")
    if any(_day(e["ex_date"]) not in sessions for e in candidates):
        raise ValueError("cash_event_off_calendar")
    if latest_split(faq_raw) >= START or manifest.get("splits") != []:
        raise ValueError("split_scope_requires_review")
    warmup = sum(_day(e["ex_date"]) <= WARMUP_END for e in candidates)
    return dict(status="issuer_cash_split_controls_validated", instrument=INSTRUMENT,
        cash_events=len(candidates), warmup_cash_events=warmup, evaluation_cash_events=len(candidates) - warmup,
        in_period_splits=0, source_binary64_cent_normalizations=normalized,
        historical_visibility="not_established", independent_price_comparison="not_tested",
        raw_price_basis="not_verified_by_issuer_history",
        split_basis_identifiability="raw_and_split_adjusted_equal_without_in_period_splits",
        other_corporate_action_completeness="not_established", total_return_calculated=False,
        cash_auto_credited=False, complete_action_book_created=False, reference_ready=False,
        use="retrospective_issuer_cash_split_controls_only")


def main(root):
    """Read private snapshots offline and publish a new receipt without overwriting one."""
    root = Path(root)
    plan = json.loads((root / "review-plan.json").read_bytes())
    raw_manifest = (root / "manifest.json").read_bytes()
    raw_calendar = (root / "calendar-plan.json").read_bytes()
    if (sha256(raw_manifest).hexdigest() != plan["manifest_sha256"]
            or sha256(raw_calendar).hexdigest() != plan["calendar_sha256"]
            or sha256(Path(__file__).read_bytes()).hexdigest() != plan["code_sha256"]):
        raise ValueError("review_binding_changed")
    shared = Path(__file__).resolve().parents[1] / "strategies/split_basis.py"
    if sha256(shared.read_bytes()).hexdigest() != plan["shared_validation_sha256"]:
        raise ValueError("shared_validation_changed")
    baseline = (root / "baseline-receipt.json").read_bytes()
    if sha256(baseline).hexdigest() != plan["baseline_result_sha256"]:
        raise ValueError("baseline_receipt_changed")
    previous = json.loads(baseline)
    if (previous.get("status") != "contract_validated" or previous.get("symbol") != "MSFT"
            or previous.get("calendar_plan_sha256") != plan["calendar_sha256"]
            or previous.get("result", {}).get("validated") != 1507):
        raise ValueError("baseline_receipt_changed")
    result = audit(json.loads(raw_manifest), json.loads(raw_calendar),
                   (root / "microsoft-dividends.xlsx").read_bytes(), (root / "microsoft-faq.html").read_bytes())
    if (type(plan.get("expected_cash_event_count")) is not int
            or result["cash_events"] != plan["expected_cash_event_count"]):
        raise ValueError("reviewed_event_count_changed")
    result.update(manifest_sha256=plan["manifest_sha256"], baseline_result_sha256=plan["baseline_result_sha256"],
                  reviewed_at_utc=datetime.now(timezone.utc).isoformat())
    with (root / "review-result.json").open("x", encoding="utf-8") as handle:
        json.dump(result, handle, sort_keys=True)
        handle.write("\n")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1]))
    except Exception:
        print('{"status":"blocked","reason":"offline_review_requires_inspection"}')
        sys.exit(1)
