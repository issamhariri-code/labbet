from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from unittest import TestCase

from api_split_comparison import SplitEvent
from api_history import HistoricalPrice, HistoricalPrices, HistoricalStream
from api_storage import _digest
from strategies.split_basis import ActionBook, CashDistribution, adjustment_window
from strategies.split_basis import Quote, SplitEvidence, ValuedPosition, apply_position_split, signal_series


DAY1, DAY2 = date(2026, 8, 10), date(2026, 8, 11)
BEFORE = datetime(2026, 8, 10, 22, tzinfo=timezone.utc)
AFTER = BEFORE + timedelta(days=1)
RAW1 = Quote("SYN", DAY1, 2000, BEFORE, "raw", "archive-pre")
RAW2 = Quote("SYN", DAY2, 1000, AFTER, "raw", "archive-post")
SPLIT = SplitEvidence("SYN", SplitEvent(DAY2, 2, 1), BEFORE + timedelta(hours=5), "notice-2-for-1")


class AdjustmentWindowTests(TestCase):
    def setUp(self):
        self.days = tuple(DAY1+timedelta(days=i) for i in range(4))
        self.now = AFTER+timedelta(days=2)
        meta = dict(currency="USD", market="XNAS", market_timezone="America/New_York",
                    price_basis="raw", schema_version="fixture-v1")
        self.stream = HistoricalStream("fixture","SYN",meta,self.days)
        rows = tuple(HistoricalPrice(day,"SYN",price,price,price,price,volume,
                                     self.now,self.now,"request","batch",str(day),"proof")
                     for day,price,volume in zip(self.days,map(Decimal,("30","15","15","45")),
                                                 (201,402,402,134),strict=True))
        self.group = HistoricalPrices("fixture","SYN",_digest(meta),self.now,rows)
        reverse = SplitEvidence("SYN",SplitEvent(self.days[-1],1,3),self.now,"reverse")
        payment = CashDistribution(self.days[2],Decimal("0.12345"),"dividend")
        self.book = ActionBook("SYN","notices","v1",DAY1,self.days[-1],self.now,(SPLIT,reverse),(payment,))

    def read(self, *books, at=None):
        return adjustment_window(self.group, books, stream=self.stream, decision_at=at or self.now,
                                 action_source="notices")

    def test_multiple_splits_inverse_volume_and_gross_cash_separate(self):
        ref, rows = self.read(self.book)
        self.assertEqual(ref,"v1")
        self.assertEqual([r.price_factor for r in rows],[Fraction(3,2),3,3,1])
        self.assertTrue(all(r.ohlc == (45,)*4 and r.volume == 134 for r in rows))
        self.assertEqual([r.distribution for r in rows],[0,0,Fraction("0.37035"),0])
        self.assertEqual(self.group.prices[0].close_price,Decimal(30))

    def test_correction_is_inclusive_and_never_used_early(self):
        later = self.now+timedelta(microseconds=1)
        revision = replace(self.book,visible_at=later,reference="v2",distributions=())
        self.assertEqual(self.read(revision,self.book),self.read(self.book))
        self.assertEqual(self.read(self.book,revision,at=later)[1][2].distribution,0)
        with self.assertRaisesRegex(ValueError,"missing_action"):
            self.read(revision)
        with self.assertRaisesRegex(ValueError,"ambiguous"):
            self.read(self.book,replace(self.book,reference="other"))

    def test_unresolved_same_day_conflict_and_duplicate_block(self):
        for book in (replace(self.book,unresolved=(DAY2,)),replace(self.book,start=DAY2),
                     replace(self.book,source="other"),replace(self.book,instrument="other",splits=()),
                     replace(self.book,distributions=(CashDistribution(DAY2,Decimal(1),"cash"),))):
            with self.assertRaises(ValueError):
                self.read(book)
        with self.assertRaisesRegex(ValueError,"duplicate"):
            replace(self.book,splits=(SPLIT,SPLIT))

    def test_adjusted_input_even_with_matching_hash_is_rejected(self):
        meta = dict(self.stream.metadata,price_basis="adjusted")
        self.stream = replace(self.stream, metadata=meta)
        self.group = replace(self.group, contract_hash=_digest(meta))
        with self.assertRaisesRegex(ValueError,"raw_contract"):
            self.read(self.book)

    def test_future_price_receipt_blocks_adjustment(self):
        row = replace(self.group.prices[0],received_at=self.now+timedelta(microseconds=1))
        self.group = replace(self.group,prices=(row,*self.group.prices[1:]))
        with self.assertRaisesRegex(ValueError,"unavailable_price"):
            self.read(self.book)


class SplitBasisTests(TestCase):
    def test_two_for_one_keeps_signal_continuous_and_preserves_position_value(self):
        before = ValuedPosition(DAY1, 100, RAW1)
        after = apply_position_split(before, SPLIT, RAW2, decision_at=AFTER)
        self.assertEqual((before.shares, before.mark.minor, before.value_minor), (100, 2000, 200_000))
        self.assertEqual((after.shares, after.mark.minor, after.value_minor), (200, 1000, 200_000))
        series = signal_series((RAW1, RAW2), SPLIT, through=DAY2, decision_at=AFTER)
        self.assertEqual(series.values, ((DAY1, Fraction(1000)), (DAY2, Fraction(1000))))
        self.assertEqual((series.price_basis, series.quote_refs, series.split_ref),
                         ("split_adjusted", ("archive-pre", "archive-post"), "notice-2-for-1"))

    def test_pre_split_decision_keeps_raw_basis_and_blocks_later_quotes(self):
        series = signal_series((RAW1,), SPLIT, through=DAY1, decision_at=BEFORE)
        self.assertEqual((series.price_basis, series.values, series.split_ref),
                         ("raw", ((DAY1, Fraction(2000)),), None))
        with self.assertRaisesRegex(ValueError, "outside the visible"):
            signal_series((RAW1, RAW2), SPLIT, through=DAY2, decision_at=BEFORE)

    def test_adjusted_quotes_and_reapplying_split_are_detected(self):
        external = replace(RAW1, minor=1000, basis="split_adjusted")
        with self.assertRaisesRegex(ValueError, "requires raw"):
            signal_series((external, RAW2), SPLIT, through=DAY2, decision_at=AFTER)
        position = apply_position_split(ValuedPosition(DAY1, 100, RAW1), SPLIT, RAW2, decision_at=AFTER)
        with self.assertRaisesRegex(ValueError, "already applied"):
            apply_position_split(position, replace(SPLIT, reference="same-event-new-ref"), RAW2, decision_at=AFTER)

    def test_effective_but_unconfirmed_split_and_cash_in_lieu_stay_unresolved(self):
        later_proof = replace(SPLIT, visible_at=AFTER + timedelta(hours=1))
        with self.assertRaisesRegex(ValueError, "not yet documented"):
            signal_series((RAW1, RAW2), later_proof, through=DAY2, decision_at=AFTER)
        reverse = replace(SPLIT, event=SplitEvent(DAY2, 1, 2))
        with self.assertRaisesRegex(ValueError, "Fractional entitlement"):
            apply_position_split(ValuedPosition(DAY1, 101, RAW1), reverse, RAW2, decision_at=AFTER)
