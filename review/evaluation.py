"""Freeze a paired evaluation population before inspecting its outcomes."""
from bisect import bisect_right
from calendar import monthrange
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from enum import Enum
from hashlib import sha256
import json


def _utc(instant: datetime) -> datetime:
    if not isinstance(instant, datetime) or instant.utcoffset() is None:
        raise ValueError("A decision time requires an explicit timezone")
    return instant.astimezone(timezone.utc)


@dataclass(frozen=True)
class DailyRequirement:
    """Rows needed before a decision. No indicator or trading logic."""
    name: str
    minimum: int
    target: int
    fields: tuple[str, ...]

    def __post_init__(self):
        if (not self.name or type(self.minimum) is not int or type(self.target) is not int
                or not 1 <= self.minimum <= self.target or not self.fields
                or not set(self.fields) <= {"open", "high", "low", "close", "volume"}):
            raise ValueError("Invalid daily requirement")


# For smoothed series, target limits the seed weight to 1% in each accumulator.
# ATR requires the previous close even for the first true range.
DAILY_REQUIREMENTS = (
    DailyRequirement("RSI14", 15, 78, ("close",)),
    DailyRequirement("ATR14", 15, 78, ("high", "low", "close")),
    DailyRequirement("EMA20", 20, 67, ("close",)),
    DailyRequirement("EMA50", 50, 166, ("close",)),
    DailyRequirement("EMA200", 200, 661, ("close",)),
    DailyRequirement("SMA200", 200, 200, ("close",)),
    DailyRequirement("relative_volume20", 21, 21, ("volume",)),
    DailyRequirement("return20", 21, 21, ("close",)),
    DailyRequirement("return60", 61, 61, ("close",)),
    DailyRequirement("prior_high252", 253, 253, ("high", "close")),
)


@dataclass(frozen=True)
class DailyCoverage:
    required: int
    calendar_shortfall: int
    missing_sessions: tuple[date, ...]
    consecutive: int

    @property
    def deficit(self):
        return self.calendar_shortfall + len(self.missing_sessions)


def daily_coverage(calendar_days, decision_day, available_days, required):
    """Count distinct prior sessions only. Callers bind source, price basis and visibility."""
    days = tuple(calendar_days)
    if (type(required) is not int or required < 1 or type(decision_day) is not date
            or any(type(day) is not date for day in days)
            or tuple(sorted(set(days))) != days or decision_day not in days):
        raise ValueError("Invalid daily calendar or decision")
    end = days.index(decision_day)
    window = days[max(0, end - required):end]
    available = set(available_days)
    if any(type(day) is not date for day in available):
        raise ValueError("Invalid archive date")
    gaps = tuple(day for day in window if day not in available)
    consecutive = len(window) if not gaps else len(window) - window.index(gaps[-1]) - 1
    return DailyCoverage(required, required - len(window), gaps, consecutive)


def history_inventory(calendar_days, decision_day, available_days):
    """Inspect one source and instrument. A row count alone cannot certify data quality."""
    days = tuple(calendar_days)
    available = tuple(available_days)
    result = {}
    for item in DAILY_REQUIREMENTS:
        coverage = daily_coverage(days, decision_day, available, item.target)
        result[item.name] = dict(minimum=item.minimum, target=item.target, fields=item.fields,
                                 minimum_met=coverage.consecutive >= item.minimum,
                                 window_complete=coverage.deficit == 0, deficit=coverage.deficit,
                                 calendar_shortfall=coverage.calendar_shortfall,
                                 missing_sessions=coverage.missing_sessions,
                                 consecutive=coverage.consecutive)
    return result


@dataclass(frozen=True)
class HistoryHorizon:
    """A dated inventory target, independent of the number of rows a provider returns."""
    version: str
    digest: str
    instruments: tuple[str, ...]
    sessions: tuple[date, ...]
    closes: tuple[datetime, ...]
    warmup: int

    @property
    def evaluation_days(self):
        return self.sessions[self.warmup:]

    def inventory(self, archive_dates):
        """Date coverage only. Historical downloads cannot establish past observability."""
        if set(archive_dates) - set(self.instruments):
            raise ValueError("unexpected_series")
        common = set(self.sessions)
        series = {}
        for name in self.instruments:
            available = set(archive_dates.get(name, ()))
            if any(type(day) is not date for day in available):
                raise ValueError("invalid_trade_date")
            common.intersection_update(available)
            missing = tuple(day for day in self.sessions if day not in available)
            series[name] = dict(required=len(self.sessions), present=len(self.sessions)-len(missing),
                                missing=missing, missing_warmup=sum(day < self.sessions[self.warmup] for day in missing))
        return dict(plan_sha256=self.digest, series=series, paired_dates=len(common),
                    calendar_complete=len(common) == len(self.sessions))

    def window(self, day, length):
        if type(length) is not int or not 1 <= length <= self.warmup or day not in self.evaluation_days:
            raise ValueError("outside_history_plan")
        end = self.sessions.index(day)
        return self.sessions[end-length:end]


def history_horizon(raw: bytes, approved_sha256: str) -> HistoryHorizon:
    """Expand a reviewed US session plan, with warm-up outside the evaluation interval."""
    if sha256(raw).hexdigest() != approved_sha256:
        raise ValueError("history_plan_changed")
    spec = json.loads(raw)
    start, stop = map(date.fromisoformat, (spec["calendar_from"], spec["through"]))
    years, warmup = spec["years"], spec["prior_sessions"]
    names = (spec["trade"], spec["market"], spec["size_reference"])
    if (spec["purpose"] != "coverage_only" or spec["basis"] != "raw" or spec["currency"] != "USD"
            or spec["timezone"] != "America/New_York" or not spec["version"]
            or type(years) is not int or years < 5 or type(warmup) is not int or warmup < 253
            or len(set(names)) != 3 or any(not isinstance(n, str) or not n.strip() for n in names)):
        raise ValueError("invalid_history_design")
    anchor_year = stop.year - years
    anniversary = date(anchor_year, stop.month, min(stop.day, monthrange(anchor_year, stop.month)[1]))

    def special_days(key):
        table = spec[key]
        if set(table) != {str(year) for year in range(start.year, stop.year+1)}:
            raise ValueError("calendar_year_missing")
        result = set()
        for year, values in table.items():
            for value in values.split():
                if len(value) != 4 or not value.isdigit():
                    raise ValueError("invalid_calendar_date")
                day = date(int(year), int(value[:2]), int(value[2:]))
                if day in result or day.weekday() >= 5 or not start <= day <= stop:
                    raise ValueError("invalid_market_exception")
                result.add(day)
        return result

    closed, early = special_days("closed"), special_days("early_close")
    if closed & early:
        raise ValueError("conflicting_market_hours")
    dates = (start + timedelta(days=i) for i in range((stop-start).days+1))
    days = tuple(day for day in dates if day.weekday() < 5 and day not in closed)
    first = bisect_right(days, anniversary)
    if first < warmup or first == len(days):
        raise ValueError("insufficient_calendar_history")
    sessions = days[first-warmup:]
    zone = ZoneInfo(spec["timezone"])
    closes = tuple(datetime.combine(d, time(13 if d in early else 16), zone).astimezone(timezone.utc)
                   for d in sessions)
    return HistoryHorizon(spec["version"], approved_sha256, names, sessions, closes, warmup)


@dataclass(frozen=True, order=True)
class Opportunity:
    decision_at: datetime
    instrument: str

    def __post_init__(self):
        if not isinstance(self.instrument, str) or not self.instrument:
            raise ValueError("An opportunity requires an instrument")
        object.__setattr__(self, "decision_at", _utc(self.decision_at))


@dataclass(frozen=True)
class Eligibility:
    decision_at: datetime
    universe_visible_at: datetime
    universe_ref: str
    members: frozenset[str]
    scheduled: frozenset[str]

    def __post_init__(self):
        now, known = _utc(self.decision_at), _utc(self.universe_visible_at)
        if (known > now or not self.universe_ref or type(self.members) is not frozenset
                or type(self.scheduled) is not frozenset
                or any(not isinstance(item, str) or not item for item in self.members | self.scheduled)):
            raise ValueError("Eligibility must use the universe visible at the decision")
        object.__setattr__(self, "decision_at", now)
        object.__setattr__(self, "universe_visible_at", known)


@dataclass(frozen=True)
class EvaluationFrame:
    calendar_version: str
    cost_version: str
    min_paired_bps: int
    eligibility: tuple[Eligibility, ...]
    opportunities: tuple[Opportunity, ...]
    fingerprint: str


def freeze_frame(eligibility: tuple[Eligibility, ...], *, calendar_version: str, cost_version: str,
                 min_paired_bps: int) -> EvaluationFrame:
    if (type(eligibility) is not tuple or not eligibility or not calendar_version or not cost_version
            or type(min_paired_bps) is not int or not 1 <= min_paired_bps <= 10_000):
        raise ValueError("An explicit evaluation frame and coverage rule are required")
    ordered = tuple(sorted(eligibility, key=lambda row: row.decision_at))
    if len({row.decision_at for row in ordered}) != len(ordered):
        raise ValueError("Duplicate eligibility at the same decision")
    opportunities = tuple(Opportunity(row.decision_at, instrument) for row in ordered
                          for instrument in sorted(row.members & row.scheduled))
    if not opportunities:
        raise ValueError("The evaluation frame has no eligible opportunity")
    content = [[row.decision_at.isoformat(), row.universe_visible_at.isoformat(), row.universe_ref,
                sorted(row.members), sorted(row.scheduled)] for row in ordered]
    wire = json.dumps(["evaluation-frame.v1", calendar_version, cost_version, min_paired_bps, content],
                      separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return EvaluationFrame(calendar_version, cost_version, min_paired_bps, ordered, opportunities,
                           sha256(wire).hexdigest())


class Status(Enum):
    DATA_READY = "data_ready"
    DATA_GAP = "data_gap"
    SIGNAL = "signal"
    NO_SIGNAL = "no_signal"
    RISK_APPROVED = "risk_approved"
    RISK_REJECTED = "risk_rejected"
    FILLED = "filled"
    UNFILLED = "unfilled"
    VALUED = "valued"
    UNRESOLVED = "unresolved"


_START = {Status.DATA_READY, Status.DATA_GAP}
_TRANSITIONS = {
    Status.DATA_READY: {Status.SIGNAL, Status.NO_SIGNAL, Status.UNRESOLVED},
    Status.SIGNAL: {Status.RISK_APPROVED, Status.RISK_REJECTED},
    Status.RISK_APPROVED: {Status.FILLED, Status.UNFILLED, Status.UNRESOLVED},
    Status.FILLED: {Status.VALUED, Status.UNRESOLVED},
}
_UNKNOWN = {Status.DATA_GAP, Status.UNRESOLVED}
_FINAL = _UNKNOWN | {Status.NO_SIGNAL, Status.RISK_REJECTED, Status.UNFILLED, Status.VALUED}


def terminal_counts(statuses: Iterable[Status]) -> dict[str, int]:
    observed = Counter(statuses)
    if observed.keys() - _FINAL:
        raise ValueError("A terminal status is required for every counted outcome")
    return {status.value: observed[status] for status in sorted(_FINAL, key=lambda item: item.value)}


@dataclass(frozen=True)
class Event:
    status: Status
    reference: str
    source_version: str | None = None
    price_basis: str | None = None
    pnl_minor: int | None = None

    def __post_init__(self):
        if not isinstance(self.status, Status) or not self.reference:
            raise ValueError("A status and an evidence reference are required")
        if self.status is Status.DATA_READY:
            if not self.source_version or self.price_basis not in {"raw", "split_adjusted"}:
                raise ValueError("Available data requires a source version and price basis")
        elif self.source_version is not None or self.price_basis is not None:
            raise ValueError("Source provenance belongs to the available-data event")
        if self.status is Status.VALUED:
            if type(self.pnl_minor) is not int:
                raise ValueError("Valued outcomes require signed net P&L in minor units")
        elif self.pnl_minor is not None:
            raise ValueError("Unvalued outcomes cannot carry estimated P&L")


@dataclass(frozen=True)
class Outcome:
    opportunity: Opportunity
    holding_open: bool
    events: tuple[Event, ...]

    def __post_init__(self):
        if (type(self.holding_open) is not bool or type(self.events) is not tuple
                or not self.events or self.events[0].status not in _START
                or self.events[-1].status not in _FINAL):
            raise ValueError("An outcome needs one complete event chain")
        if any(following.status not in _TRANSITIONS.get(previous.status, ())
               for previous, following in zip(self.events, self.events[1:])):
            raise ValueError("Invalid outcome transition")

    @property
    def final(self) -> Status:
        return self.events[-1].status

    @property
    def valuation_uncertain(self) -> bool:
        return self.holding_open and self.final in _UNKNOWN


@dataclass(frozen=True)
class Report:
    frame: EvaluationFrame
    strategy_version: str
    outcomes: tuple[Outcome, ...]

    def __post_init__(self):
        if (not self.strategy_version or type(self.outcomes) is not tuple
                or tuple(item.opportunity for item in self.outcomes) != self.frame.opportunities):
            raise ValueError("Each frozen opportunity requires exactly one explicit outcome")

    @property
    def counts(self) -> dict[str, int]:
        return terminal_counts(outcome.final for outcome in self.outcomes)


def make_report(frame: EvaluationFrame, *, strategy_version: str, outcomes: tuple[Outcome, ...]) -> Report:
    if not strategy_version or type(outcomes) is not tuple:
        raise ValueError("A strategy version and a complete outcome tuple are required")
    ordered = tuple(sorted(outcomes, key=lambda outcome: outcome.opportunity))
    return Report(frame, strategy_version, ordered)


@dataclass(frozen=True)
class Comparison:
    denominator: int
    paired_resolved: int
    status: str
    candidate_counts: dict[str, int]
    baseline_counts: dict[str, int]


def compare_reports(candidate: Report, baseline: Report) -> Comparison:
    if candidate.frame != baseline.frame:
        raise ValueError("Candidate and baseline require the same frozen evaluation frame")
    paired = 0
    for left, right in zip(candidate.outcomes, baseline.outcomes, strict=True):
        first, second = left.events[0], right.events[0]
        if first.status is second.status is Status.DATA_READY:
            if (first.source_version, first.price_basis, first.reference) != (
                    second.source_version, second.price_basis, second.reference):
                raise ValueError("Paired strategies require the same data evidence and price basis")
        paired += left.final not in _UNKNOWN and right.final not in _UNKNOWN
    total = len(candidate.frame.opportunities)
    status = "coverage_met" if paired * 10_000 >= total * candidate.frame.min_paired_bps else "insufficient_evidence"
    return Comparison(total, paired, status, candidate.counts, baseline.counts)
