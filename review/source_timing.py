"""Measure primary-source visibility from a frozen schedule without sending orders."""
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from hashlib import sha256
import json
import re

from api_history import HistoricalStream
from api_history_selection import capture_visible_price_selection
from risk.portfolio import HoldingReview, Portfolio, RiskLimits, allocate_buys


def _utc(instant: datetime) -> datetime:
    if not isinstance(instant, datetime) or instant.utcoffset() is None:
        raise ValueError("An explicit timezone is required")
    return instant.astimezone(timezone.utc)


def _is_sha256(value) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


class Mode(Enum):
    CONTROLLED = "controlled"
    OBSERVED = "observed"


@dataclass(frozen=True)
class Requirement:
    instrument: str
    contract_hash: str
    sessions: tuple[date, ...]
    manifest_hash: str | None = None

    def __post_init__(self):
        if (not self.instrument or not self.contract_hash or type(self.sessions) is not tuple
                or not self.sessions or any(type(day) is not date for day in self.sessions)
                or self.sessions != tuple(sorted(set(self.sessions)))):
            raise ValueError("A requirement needs its identity, contract and exact sessions")
        if self.manifest_hash is not None and not _is_sha256(self.manifest_hash):
            raise ValueError("Invalid availability manifest hash")

    def fingerprint_fields(self):
        fields = [self.instrument, self.contract_hash, [day.isoformat() for day in self.sessions]]
        if self.manifest_hash is not None:
            fields.append(self.manifest_hash)
        return fields


@dataclass(frozen=True)
class Checkpoint:
    at: datetime
    requirements: tuple[Requirement, ...]

    def __post_init__(self):
        object.__setattr__(self, "at", _utc(self.at))
        if (type(self.requirements) is not tuple or not self.requirements
                or len({need.instrument for need in self.requirements}) != len(self.requirements)):
            raise ValueError("Each checkpoint needs unique instrument requirements")


@dataclass(frozen=True)
class VisibilityPlan:
    version: str
    strategy_version: str
    source: str
    feed_product: str
    config_version: str
    mode: Mode
    checkpoints: tuple[Checkpoint, ...]
    min_timely_decisions_bps: int
    max_missing_instruments: int
    max_lateness: timedelta
    observation_window: timedelta
    observation_lead: timedelta

    def __post_init__(self):
        if (not all((self.version, self.strategy_version, self.source, self.feed_product, self.config_version))
                or not isinstance(self.mode, Mode) or type(self.checkpoints) is not tuple
                or not self.checkpoints
                or not 1 <= self.min_timely_decisions_bps <= 10_000 or self.max_missing_instruments < 0
                or not timedelta(0) <= self.max_lateness <= self.observation_window
                or self.observation_window <= timedelta(0) or self.observation_lead < timedelta(0)):
            raise ValueError("The feed, schedule and tolerances must be locked before measurement")
        # Observed measurements bind the source profile hash and each instrument's dated schedule.
        if self.mode is Mode.OBSERVED and (not _is_sha256(self.config_version) or any(
                need.manifest_hash is None for point in self.checkpoints for need in point.requirements)):
            raise ValueError("Observed measurements require a profile hash and an availability manifest per instrument")
        times = tuple(item.at for item in self.checkpoints)
        if times != tuple(sorted(set(times))):
            raise ValueError("Decision checkpoints must be ordered and unique")

    @property
    def fingerprint(self) -> str:
        checkpoints = [[point.at.isoformat(), [req.fingerprint_fields()
                        for req in sorted(point.requirements, key=lambda req: req.instrument)]]
                       for point in self.checkpoints]
        version = "source-timing.v2" if self.mode is Mode.OBSERVED else "source-timing.v1"
        document = [version, self.version, self.strategy_version, self.source, self.feed_product,
                    self.config_version, self.mode.value, self.min_timely_decisions_bps,
                    self.max_missing_instruments, str(self.max_lateness), str(self.observation_window),
                    str(self.observation_lead), checkpoints]
        return sha256(json.dumps(document, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


@dataclass(frozen=True)
class VisibilitySample:
    mode: Mode
    plan_fingerprint: str
    decision_at: datetime
    instrument: str
    source: str
    config_version: str
    contract_hash: str
    sessions: tuple[date, ...]
    confirmed_at: datetime
    evidence_ref: str
    archive_receipt: bytes | None = None
    request_documents: tuple[str, ...] = field(default=(), repr=False)

    def __post_init__(self):
        object.__setattr__(self, "decision_at", _utc(self.decision_at))
        object.__setattr__(self, "confirmed_at", _utc(self.confirmed_at))
        if (not isinstance(self.mode, Mode)
                or not all((self.plan_fingerprint, self.instrument, self.source, self.config_version,
                            self.contract_hash, self.evidence_ref))
                or type(self.sessions) is not tuple or self.sessions != tuple(sorted(set(self.sessions)))):
            raise ValueError("A sample needs explicit scope and validated evidence")


def capture_visibility(connection, plan: VisibilityPlan, checkpoint: Checkpoint,
                       stream: HistoricalStream) -> VisibilitySample:
    """Capture the current archive, preserving the exact read receipt as evidence."""
    need = next((item for item in checkpoint.requirements if item.instrument == stream.instrument_id), None)
    if (checkpoint not in plan.checkpoints or need is None or stream.source_id != plan.source
            or need.sessions != stream.sessions):
        raise ValueError("The capture is outside the frozen schedule")
    selection = capture_visible_price_selection(connection, streams=(stream,))
    group, = selection.prices
    if group.contract_hash != need.contract_hash:
        raise ValueError("The receipt has a different data contract")
    documents = ()
    if plan.mode is Mode.OBSERVED:
        documents = tuple(sorted({row.request_document for row in group.prices}))
    sample = VisibilitySample(plan.mode, plan.fingerprint, checkpoint.at, group.instrument_id, plan.source,
                              plan.config_version, group.contract_hash, tuple(row.trade_date for row in group.prices),
                              group.cutoff, selection.receipt_sha256, selection.receipt, documents)
    if plan.mode is Mode.OBSERVED:
        _verify_archive_evidence(sample, need)
    return sample


def _verify_archive_evidence(sample: VisibilitySample, requirement: Requirement):
    raw = sample.archive_receipt
    if type(raw) is not bytes or sha256(raw).hexdigest() != sample.evidence_ref:
        raise ValueError("An observed sample requires its archive receipt")
    try:
        document = json.loads(raw)
        group, = document["streams"]
        cutoff = _utc(datetime.fromisoformat(document["inclusive_cutoff_utc"]))
        sessions = tuple(date.fromisoformat(row["trade_date"]) for row in group["prices"])
        if ((document["version"], group["source_id"], group["instrument_id"], group["contract_hash"],
             cutoff, sessions) != ("labbet.history-selection.v1", sample.source, sample.instrument,
                                    sample.contract_hash, sample.confirmed_at, sample.sessions)):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ValueError("Archive receipt and visibility sample disagree") from None

    if sample.mode is Mode.OBSERVED:
        try:
            expected = {row["provenance_hash"] for row in group["prices"]}
            actual = set()
            for serialized in sample.request_documents:
                if type(serialized) is not str:
                    raise ValueError
                proof = json.loads(serialized)
                if (proof["profile_config_hash"] != sample.config_version
                        or proof["manifest_hash"] != requirement.manifest_hash):
                    raise ValueError
                actual.add(sha256(serialized.encode("utf-8")).hexdigest())
            if not expected or actual != expected or len(actual) != len(sample.request_documents):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise ValueError("Archived requests disagree with the bound profile or availability manifest") from None


@dataclass(frozen=True)
class InstrumentTiming:
    instrument: str
    status: str
    first_confirmed_at: datetime | None
    evidence_ref: str | None

    @property
    def data_ready_for_new_buy(self) -> bool:
        return self.status == "timely"


@dataclass(frozen=True)
class DecisionTiming:
    at: datetime
    instruments: tuple[InstrumentTiming, ...]
    holding_reviews: tuple[HoldingReview, ...]


@dataclass(frozen=True)
class VisibilityReport:
    mode: Mode
    plan_version: str
    plan_fingerprint: str
    planned_decisions: int
    timely_decisions: int
    late_instruments: int
    missing_instruments: int
    failures: tuple[str, ...]
    decisions: tuple[DecisionTiming, ...]
    orders_sent: int = 0


def assess_visibility(plan: VisibilityPlan, samples: tuple[VisibilitySample, ...], *,
                      portfolios: dict[datetime, Portfolio], risk_limits: RiskLimits,
                      reviewed_until: datetime) -> VisibilityReport:
    until = _utc(reviewed_until)
    if until < plan.checkpoints[-1].at + plan.observation_window:
        raise ValueError("The observation window has not finished")
    plan_hash = plan.fingerprint
    requirements = {(point.at, req.instrument): req for point in plan.checkpoints for req in point.requirements}
    if set(portfolios) != {point.at for point in plan.checkpoints}:
        raise ValueError("Each decision requires its frozen portfolio snapshot")
    eligible = {}
    for sample in samples:
        key = sample.decision_at, sample.instrument
        req = requirements.get(key)
        if (sample.mode is not plan.mode or sample.plan_fingerprint != plan_hash
                or req is None or sample.source != plan.source or sample.config_version != plan.config_version
                or sample.contract_hash != req.contract_hash
                or not sample.decision_at - plan.observation_lead <= sample.confirmed_at
                <= min(until, sample.decision_at + plan.observation_window)):
            raise ValueError("Evidence is outside the frozen measurement")
        if plan.mode is Mode.OBSERVED or sample.archive_receipt is not None:
            _verify_archive_evidence(sample, req)
        if not set(req.sessions) <= set(sample.sessions):
            continue
        recorded = eligible.get(key)
        if recorded is None or (sample.confirmed_at, sample.evidence_ref) < (recorded.confirmed_at, recorded.evidence_ref):
            eligible[key] = sample

    decisions = []
    timely = late = missing = 0
    worst_lateness = timedelta(0)
    for point in plan.checkpoints:
        rows = []
        for need in point.requirements:
            item = eligible.get((point.at, need.instrument))
            if item is None:
                rows.append(InstrumentTiming(need.instrument, "missing", None, None))
                missing += 1
            else:
                delay = item.confirmed_at - point.at
                status = "late" if delay > timedelta(0) else "timely"
                late += status == "late"
                worst_lateness = max(worst_lateness, delay)
                rows.append(InstrumentTiming(need.instrument, status, item.confirmed_at, item.evidence_ref))
        timely += all(row.data_ready_for_new_buy for row in rows)
        portfolio = portfolios[point.at]
        reviews = allocate_buys(portfolio, (), decision_id=plan.version, decision_at=point.at,
                                limits=risk_limits).holdings
        decisions.append(DecisionTiming(point.at, tuple(rows), reviews))
    count = len(plan.checkpoints)
    failures = tuple(metric for metric, failed in (
        ("timely_decision_coverage", timely * 10_000 < plan.min_timely_decisions_bps * count),
        ("missing_instruments", missing > plan.max_missing_instruments),
        ("max_lateness", worst_lateness > plan.max_lateness),
    ) if failed)
    return VisibilityReport(plan.mode, plan.version, plan_hash, count, timely, late, missing, failures, tuple(decisions))
