from dataclasses import replace
from datetime import timedelta
from unittest import TestCase

from strategies.research_signals import Bar, Event, CHANNELS, evidence, history, regime, route, visible_events
from test_trading_windows import DAYS, at


NOW = at(DAYS[0], 9)
DAY = NOW.date()
DATES = tuple(DAY - timedelta(days=i) for i in range(253, 0, -1))
OLD = NOW - timedelta(hours=16)


def bars(name="X"):
    return tuple(Bar(name, d, OLD, 110, 90, 110 if d == DATES[-1] else 100,
                     250 if d == DATES[-1] else 100, "fixture", "raw", str(d)) for d in DATES)


def news():
    return Event("X", "n", "r1", "news", OLD, OLD, 1, before_minor=100, before_at=OLD-timedelta(hours=1))


class SignalsTests(TestCase):
    def test_calendar_revisions_and_gaps(self):
        def read(series):
            return history(series, DATES, "X", NOW, "fixture", "raw")
        rows = bars()
        future = replace(rows[-1], visible=NOW+timedelta(seconds=1), close=96)
        self.assertEqual(read(rows+(future,)), rows)
        self.assertIsNone(read(rows[1:]))
        self.assertEqual(read(rows+(replace(future, visible=NOW),))[-1].close, 96)
        for bad in (replace(future, visible=OLD), replace(rows[0], basis="adjusted"),
                    replace(rows[0], volume=-1), replace(rows[0], close=1000)):
            with self.assertRaises(ValueError):
                read(rows+(bad,))

    def test_market_states(self):
        rows = bars("M")
        self.assertEqual(regime(rows), "up")
        for value, label in ((100,"range"), (90,"down")):
            self.assertEqual(regime(rows[:-1]+(replace(rows[-1],close=value),)), label)
        self.assertEqual(regime(tuple(replace(r,close=90 if i%2 else 110)
                                      for i,r in enumerate(rows))), "volatile")

    def test_revision_and_unavailable_consensus(self):
        original = news()
        correction = replace(original, visible=NOW, revision="r2", direction=-1)
        self.assertEqual(visible_events((correction,original), "X", NOW), (correction,))
        self.assertEqual(visible_events((correction,original), "X", OLD), (original,))
        with self.assertRaises(ValueError):
            visible_events((replace(original,kind="earnings",actual=5,consensus=4,consensus_visible=OLD),),"X",NOW)

    def test_hypotheses_and_ablation(self):
        insider = Event("X","a","1","insider",OLD,OLD,1,actor="a")
        items = (news(), insider, replace(insider,identity="b",actor="b"),
                 Event("X","r","1","earnings",OLD,OLD,actual=5,consensus=4,
                       consensus_visible=OLD-timedelta(seconds=1)),
                 Event("*","m","1","macro",OLD,OLD,event_day=DAY))
        facts = evidence(bars(),bars("M"),visible_events(items,"X",NOW),CHANNELS,NOW,DAY)
        self.assertEqual(facts["H1"], "with_news")
        self.assertTrue(all(facts[k] for k in ("H2","H3","H4","H5")))
        self.assertEqual([route(facts,v) for v in ("B0","B1","B2","B3")],
                         ["candidate","macro_blackout","candidate","macro_blackout"])
        self.assertEqual(route(dict(facts,sentiment=-1),"B2"), "negative_news")
        self.assertEqual(evidence(bars(),bars("M"),(insider,insider),CHANNELS,NOW,DAY)["H4"], False)

    def test_unknown_coverage_and_short_history(self):
        facts = evidence(bars()[-21:],bars("M"),(),(),NOW,DAY)
        self.assertIsNone(facts["H3"])
        self.assertEqual(facts["H1"], "unknown")
        self.assertEqual(route(facts,"B3"),"unknown_event_coverage")
        self.assertEqual(route(facts,"B2"),"unknown_news_coverage")
        self.assertEqual(evidence(bars(),bars("M"),(),CHANNELS,NOW,DAY)["H1"],"without_news")
