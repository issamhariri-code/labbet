"""Synthetic issuer documents. Amounts are fictional and no network is used."""
from copy import deepcopy
from datetime import date, timedelta
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from review import msft_reference_basis as basis


FAQ = (b"<html><p>The most recent split was a 2-for-1 common stock split announced on January 16, 2003. "
       b"The stock traded at the new split price on February 18, 2003.</p></html>")
ROWS = [
    ("1.00", "2020-09-15", "2020-11-19", "2020-11-20", "2020-12-10"),
    ("1.25", "2020-12-02", "2021-02-17", "2021-02-18", "2021-03-11"),
    ("1.50", "2022-03-15", "2022-05-18", "2022-05-19", "2022-06-09"),
    ("2.00", "2026-09-15", "2026-11-19", "2026-11-19", "2026-12-10"),
    ("2.00", "2026-12-02", "2027-02-18", "2027-02-18", "2027-03-11"),
]
URI = basis.NS["m"]


def workbook(rows=ROWS, *, format_code="$0.00", date1904="0"):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as z:
        book = ET.Element("workbook", xmlns=URI)
        ET.SubElement(book, "workbookPr", date1904=date1904)
        sheets = ET.SubElement(book, "sheets")
        for i, name in enumerate(basis.SHEETS, 1):
            ET.SubElement(sheets, "sheet", name=name, sheetId=str(i))
        z.writestr("xl/workbook.xml", ET.tostring(book))
        styles = ET.Element("styleSheet", xmlns=URI)
        fmts = ET.SubElement(styles, "numFmts")
        ET.SubElement(fmts, "numFmt", numFmtId="8", formatCode=format_code)
        xfs = ET.SubElement(styles, "cellXfs"); ET.SubElement(xfs, "xf", numFmtId="8")
        z.writestr("xl/styles.xml", ET.tostring(styles))
        for i in range(1, 4):
            sheet = ET.Element("worksheet", xmlns=URI); data = ET.SubElement(sheet, "sheetData")
            header = ET.SubElement(data, "row", r="1")
            for col, value in zip("ABCDEF", basis.HEADERS):
                cell = ET.SubElement(header, "c", r=col + "1", t="inlineStr")
                ET.SubElement(ET.SubElement(cell, "is"), "t").text = value
            for index, values in enumerate(rows if i == 1 else [], 2):
                row = ET.SubElement(data, "row", r=str(index))
                period = ET.SubElement(row, "c", r="A" + str(index), t="inlineStr")
                ET.SubElement(ET.SubElement(period, "is"), "t").text = "synthetic period"
                for col, value in zip("BCDEF", values):
                    cell = ET.SubElement(row, "c", r=col + str(index), s="0")
                    if col != "B":
                        value = str((date.fromisoformat(value) - date(1899, 12, 30)).days)
                    ET.SubElement(cell, "v").text = value
            z.writestr(f"xl/worksheets/sheet{i}.xml", ET.tostring(sheet))
    return buffer.getvalue()


def inputs():
    source = workbook()
    events = [dict(kind="cash_dividend", currency="USD", amount=a, announced=ann,
                   ex_date=ex, record_date=record, payable_date=pay) for a, ann, ex, record, pay in ROWS[1:4]]
    warm = [date(2020, 12, 10) + timedelta(days=i) for i in range(252)] + [date(2021, 12, 10)]
    # This fixture is a sorted synthetic session list, not an exchange-calendar test.
    evaluation = [date(2021, 12, 13) + timedelta(days=i) for i in range(1253)]
    evaluation = sorted(set(evaluation + [date(2026, 11, 19), date(2026, 12, 10)]))
    evaluation.pop(1)
    calendar = dict(version="ref01-msft-calendar-v1", instrument="XNAS:MSFT",
        warmup={"sessions": 253}, evaluation={"sessions": 1254},
        sessions=[d.isoformat() for d in warm + evaluation])
    manifest = dict(version="ref01-msft-actions-basis-v1", instrument="XNAS:MSFT", currency="USD",
        **{"from": "2020-12-10", "through": "2026-12-10"}, observed_at="2026-12-26T20:00:00+00:00",
        historical_visibility="not_established", cash_events=events, splits=[],
        sources={"dividends": {"sha256": sha256(source).hexdigest()}, "split_statement": {"sha256": sha256(FAQ).hexdigest()}},
        basis_policy=dict(input_basis="raw", split_adjustment_passes=0,
                          cash_treatment="ex_date_reference_only", cash_auto_credit=False, total_return=False))
    return manifest, calendar, source


class IssuerControls(unittest.TestCase):
    def test_hand_checked_cash_counts_and_date_meanings(self):
        manifest, calendar, source = inputs()
        result = basis.audit(manifest, calendar, source, FAQ)
        self.assertEqual((result["cash_events"], result["warmup_cash_events"], result["evaluation_cash_events"]), (3, 1, 2))
        self.assertFalse(result["reference_ready"])
        self.assertFalse(result["cash_auto_credited"])
        self.assertFalse(result["complete_action_book_created"])
        self.assertEqual(result["independent_price_comparison"], "not_tested")

    def test_missing_extra_duplicate_and_unordered_events(self):
        manifest, calendar, source = inputs()
        for events in (manifest["cash_events"][:-1], manifest["cash_events"] * 2,
                       list(reversed(manifest["cash_events"])), []):
            with self.subTest(events=events):
                changed = deepcopy(manifest); changed["cash_events"] = events
                with self.assertRaises(ValueError): basis.audit(changed, calendar, source, FAQ)

    def test_changed_amount_or_record_instead_of_ex_date(self):
        manifest, calendar, source = inputs()
        for key, value in (("amount", "1.26"), ("amount", "1.250001"),
                           ("ex_date", "2021-02-18"), ("record_date", "2021-02-19"),
                           ("payable_date", "2021-03-12"), ("currency", "SEK")):
            with self.subTest(key=key, value=value):
                changed = deepcopy(manifest); changed["cash_events"][0][key] = value
                with self.assertRaises(ValueError): basis.audit(changed, calendar, source, FAQ)

    def test_wrong_identity_scope_or_future_knowledge_claim(self):
        manifest, calendar, source = inputs()
        for key, value in (("instrument", "XNAS:ONDS"), ("through", "2026-12-11"),
                           ("observed_at", "2021-01-01T00:00:00+00:00"),
                           ("historical_visibility", "known_in_2021")):
            with self.subTest(key=key):
                changed = deepcopy(manifest); changed[key] = value
                with self.assertRaises(ValueError): basis.audit(changed, calendar, source, FAQ)

    def test_changed_sources_are_not_silently_adopted(self):
        manifest, calendar, source = inputs()
        with self.assertRaises(ValueError): basis.audit(manifest, calendar, source + b" ", FAQ)
        with self.assertRaises(ValueError): basis.audit(manifest, calendar, source, FAQ + b" ")

    def test_no_double_adjustment_or_implicit_cash_credit(self):
        manifest, calendar, source = inputs()
        for key, value in (("input_basis", "split_adjusted"), ("split_adjustment_passes", 1),
                           ("split_adjustment_passes", False), ("cash_auto_credit", True),
                           ("total_return", True)):
            with self.subTest(key=key):
                changed = deepcopy(manifest); changed["basis_policy"][key] = value
                with self.assertRaises(ValueError): basis.audit(changed, calendar, source, FAQ)

    def test_unexpected_split_requires_a_new_review(self):
        manifest, calendar, source = inputs()
        manifest["splits"] = [{"ex_date": "2022-01-03"}]
        with self.assertRaises(ValueError): basis.audit(manifest, calendar, source, FAQ)
        with self.assertRaises(ValueError): basis.latest_split(FAQ.replace(b"2003", b"2023"))

    def test_explicit_binary64_display_normalization(self):
        changed = list(ROWS); row = list(changed[1]); row[0] = "0.56000000000000005"; changed[1] = tuple(row)
        events, normalized = basis.issuer_dividends(workbook(changed))
        self.assertEqual(events[0]["amount"], "0.56")
        self.assertEqual(normalized, 1)
        for value in ("0.565", "0.560001", "NaN", "0", "-1"):
            with self.subTest(value=value):
                row[0] = value; changed[1] = tuple(row)
                with self.assertRaises(ValueError): basis.issuer_dividends(workbook(changed))

    def test_source_layout_epoch_and_missing_coverage(self):
        for raw in (workbook(date1904="1"), workbook(format_code="0.000"), workbook(ROWS[1:4])):
            with self.subTest(raw_length=len(raw)):
                with self.assertRaises(ValueError): basis.issuer_dividends(raw)

    def test_changed_calendar_or_event_off_calendar(self):
        manifest, calendar, source = inputs()
        changed = deepcopy(calendar); changed["sessions"][-1] = "2026-12-11"
        with self.assertRaises(ValueError): basis.audit(manifest, changed, source, FAQ)
        changed = deepcopy(calendar)
        changed["sessions"].remove("2021-02-17")
        changed["sessions"].append("2021-09-01")
        changed["sessions"].sort()
        with self.assertRaisesRegex(ValueError, "cash_event_off_calendar"):
            basis.audit(manifest, changed, source, FAQ)

    def test_invalid_date_order_and_zero_amount(self):
        manifest, calendar, source = inputs()
        for key, value in (("announced", "2021-02-19"), ("amount", "0.00"), ("ex_date", "20210217")):
            changed = deepcopy(manifest); changed["cash_events"][0][key] = value
            with self.assertRaises(ValueError): basis.audit(changed, calendar, source, FAQ)

    def test_offline_entrypoint_binds_receipts_and_preserves_output(self):
        manifest, calendar, source = inputs()
        with TemporaryDirectory() as location:
            root = Path(location)
            files = {"manifest.json": json.dumps(manifest).encode(), "calendar-plan.json": json.dumps(calendar).encode(),
                     "microsoft-dividends.xlsx": source, "microsoft-faq.html": FAQ}
            baseline = dict(status="contract_validated", symbol="MSFT", result={"validated": 1507},
                            calendar_plan_sha256=sha256(files["calendar-plan.json"]).hexdigest())
            files["baseline-receipt.json"] = json.dumps(baseline).encode()
            for name, raw in files.items(): (root / name).write_bytes(raw)
            plan = dict(manifest_sha256=sha256(files["manifest.json"]).hexdigest(),
                calendar_sha256=sha256(files["calendar-plan.json"]).hexdigest(), expected_cash_event_count=3,
                baseline_result_sha256=sha256(files["baseline-receipt.json"]).hexdigest(),
                code_sha256=sha256(Path(basis.__file__).read_bytes()).hexdigest(),
                shared_validation_sha256=sha256((Path(basis.__file__).resolve().parents[1] / "strategies/split_basis.py").read_bytes()).hexdigest())
            (root / "review-plan.json").write_text(json.dumps(plan))
            with patch("builtins.print"):
                self.assertEqual(basis.main(root), 0)
                before = (root / "review-result.json").read_bytes()
                with self.assertRaises(FileExistsError): basis.main(root)
                self.assertEqual((root / "review-result.json").read_bytes(), before)
            plan["code_sha256"] = "0" * 64
            (root / "review-plan.json").write_text(json.dumps(plan))
            with self.assertRaises(ValueError): basis.main(root)


if __name__ == "__main__":
    unittest.main()
