"""Point-in-time, long-only research hypotheses. All amounts use integer minor units."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction
from statistics import median

from execution.trading_windows import _utc


VERSION = "research-signals-v1"
VARIANTS = ("B0", "B1", "B2", "B3")
CHANNELS = {"news", "earnings", "insider", "macro"}


@dataclass(frozen=True)
class Bar:
    instrument: str
    day: date
    visible: datetime
    high: int
    low: int
    close: int
    volume: int
    source: str
    basis: str
    revision: str


@dataclass(frozen=True)
class Event:
    instrument: str
    identity: str
    revision: str
    kind: str
    published: datetime
    visible: datetime
    direction: int = 0
    actor: str = ""
    actual: int | None = None
    consensus: int | None = None
    consensus_visible: datetime | None = None
    event_day: date | None = None
    before_minor: int | None = None
    before_at: datetime | None = None


def history(rows, sessions, instrument, at, source, basis):
    """Select the latest visible revision on each required session."""
    if (len(sessions) < 21 or tuple(sorted(set(sessions))) != sessions
            or sessions[-1] >= at.date() or not source or not basis or not instrument):
        raise ValueError("invalid_calendar_or_identity")
    required = set(sessions)
    selected = {}
    seen = {}
    for bar in rows:
        if bar.day not in required or _utc(bar.visible) > _utc(at):
            continue
        if ((bar.instrument, bar.source, bar.basis) != (instrument, source, basis)
                or not bar.revision or bar.visible.date() < bar.day
                or any(type(v) is not int for v in (bar.low, bar.close, bar.high, bar.volume))
                or not 0 < bar.low <= bar.close <= bar.high or bar.volume < 0):
            raise ValueError("invalid_price_input")
        key = (bar.day, _utc(bar.visible))
        if seen.setdefault(key, bar) != bar:
            raise ValueError("ambiguous_revision")
        if bar.day not in selected or _utc(selected[bar.day].visible) < key[1]:
            selected[bar.day] = bar
    if len(selected) != len(required):
        return None
    return tuple(selected[day] for day in sessions)


def visible_events(events, instrument, at):
    selected, versions = {}, {}
    for event in events:
        if _utc(event.visible) > _utc(at):
            continue
        if (event.kind not in CHANNELS or not event.identity or not event.revision
                or event.instrument != ("*" if event.kind == "macro" else instrument)
                or _utc(event.published) > _utc(event.visible)
                or type(event.direction) is not int or event.direction not in (-1, 0, 1)):
            raise ValueError("invalid_event")
        if event.kind == "earnings" and (
                type(event.actual) is not int or type(event.consensus) is not int
                or event.consensus_visible is None or _utc(event.consensus_visible) >= _utc(event.published)):
            raise ValueError("unavailable_consensus")
        if event.kind == "macro" and type(event.event_day) is not date:
            raise ValueError("missing_macro_session")
        if event.kind == "insider" and not event.actor:
            raise ValueError("missing_actor")
        if event.before_minor is not None or event.before_at is not None:
            if (type(event.before_minor) is not int or event.before_minor <= 0
                    or event.before_at is None or _utc(event.before_at) >= _utc(event.published)):
                raise ValueError("invalid_event_reference")
        key = (event.kind, event.identity)
        if versions.setdefault((key, _utc(event.visible)), event) != event:
            raise ValueError("ambiguous_event")
        if key not in selected or _utc(selected[key].visible) < _utc(event.visible):
            selected[key] = event
    return tuple(selected[key] for key in sorted(selected))


def regime(market):
    changes = [Fraction(b.close - a.close, a.close) for a, b in zip(market[-21:], market[-20:])]
    trend = Fraction(market[-1].close - market[-21].close, market[-21].close)
    if sum(abs(change) for change in changes) >= Fraction(60, 100):
        return "volatile"
    if abs(trend) < Fraction(2, 100):
        return "range"
    return "up" if trend > 0 else "down"


def price_evidence(prices):
    """Existing price-only rules, independent of market and event context."""
    last = prices[-1]
    prior = prices[-21:-1]
    volume = sum(row.volume for row in prior)
    spike = 20 * last.volume * 2 >= 5 * volume if volume else None
    trend = last.close > prior[0].close
    change = last.close - prior[-1].close
    rebound = last.close < median(row.close for row in prior) and change > 0
    peak = max(row.high for row in prices[-253:-1]) if len(prices) >= 253 else None
    high_setup = None if peak is None or spike is None else spike and trend and last.close * 100 >= 98 * peak
    return dict(trend=trend, rebound=rebound, spike=spike,
                positive_move=change > 0, H3=high_setup)


def evidence(prices, market, events, coverage, at, session):
    """Thresholds are research assumptions, never production parameters."""
    if not set(coverage) <= CHANNELS or session < at.date():
        raise ValueError("invalid_scope")
    price = price_evidence(prices)
    trend, rebound, spike = price["trend"], price["rebound"], price["spike"]
    state = regime(market)
    signal = (state == "up" and trend) or (state == "range" and rebound)
    recent = [item for item in events if _utc(at) - _utc(item.published) <= timedelta(days=3)]
    news = [item for item in recent if item.kind == "news"]
    reports = [item for item in recent if item.kind == "earnings"]
    actors = {item.actor for item in events if item.kind == "insider" and item.direction == 1
              and _utc(at) - _utc(item.published) <= timedelta(days=30)}
    macro = any(item.kind == "macro" and item.event_day == session for item in events)
    direction = sum(item.direction for item in news)
    high_setup = price["H3"]
    group = "unknown"
    if "news" in coverage and spike is not None:
        group = "no_spike" if not spike else ("with_news" if news else "without_news")
    earnings = any(item.actual > item.consensus for item in reports) if "earnings" in coverage else None
    cluster = spike and len(actors) >= 2 if "insider" in coverage else None
    blocked = macro if "macro" in coverage else None
    return dict(regime=state, trend=trend, rebound=rebound, spike=spike, H1=group, H2=earnings,
                H3=high_setup, H4=cluster, H5=blocked, sentiment=direction if "news" in coverage else None,
                baseline=signal, positive_move=price["positive_move"], event_refs=[(e.identity, e.revision) for e in events])


def route(features, variant):
    if variant not in VARIANTS:
        raise ValueError("unknown_variant")
    if features["regime"] in ("down", "volatile"):
        return "regime_filter"
    if features["spike"] is None:
        return "unknown_volume"
    if variant in ("B1", "B3"):
        if any(features[k] is None for k in ("H2", "H4", "H5")):
            return "unknown_event_coverage"
        if features["H5"]:
            return "macro_blackout"
    if variant in ("B2", "B3"):
        if features["H1"] == "unknown":
            return "unknown_news_coverage"
        if features["sentiment"] < 0:
            return "negative_news"
    candidate = features["baseline"] or features["H3"] is True
    if variant in ("B1", "B3"):
        candidate |= features["H2"] or features["H4"]
    if variant in ("B2", "B3"):
        candidate |= (features["H1"] == "with_news" and features["positive_move"]
                      and features["sentiment"] > 0)
    return "candidate" if candidate else "no_signal"
