"""Score a fixed calendar of paired, one-share retrospective intraday decisions."""
from collections import Counter
from dataclasses import dataclass
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext
from hashlib import sha256
import json

from review.evaluation import Status, terminal_counts


ZERO = Decimal(0)
CENT = Decimal("0.01")
MEAN_UNIT = Decimal("0.000000001")


def report_usd(value: Decimal | None, unit: Decimal | None = None) -> str | None:
    if value is None:
        return None
    if unit is not None:
        shown = value.quantize(unit, rounding=ROUND_HALF_EVEN)
        return format(abs(shown) if shown == 0 else shown, "f")
    return format(value.normalize(), "f") if value else "0"


def _check_policy(plan: dict) -> None:
    execution = plan["execution"]
    costs = execution["costs"]
    evaluation = plan["evaluation"]
    comparison = evaluation["comparison"]
    if (plan["mode"] != "retrospective_reconstruction" or plan["sample_role"] != "development"
            or plan["strategy"]["signal"] != "previous_close_gt_lagged_close"
            or plan["strategy"]["no_signal_pnl_minor"] != 0
            or plan["baseline"]["signal"] != "long_on_every_eligible_decision"
            or evaluation["population"] != "fixed_trading_calendar"
            or evaluation["shared_input_policy"] != "require_complete_signal_window"
            or comparison["metric"] != "candidate_net_pnl_minus_baseline_per_planned_decision"
            or comparison["incomplete_outcome_policy"] != "insufficient_evidence"
            or comparison["report_all_terminal_status_counts"] is not True
            or execution["position_policy"] != "independent_flat_start_intraday_long"
            or execution["shares"] != 1 or execution["holding_sessions"] != 1
            or (execution["entry_order"], execution["exit_order"]) != ("market-on-open", "market-on-close")
            or execution["fill_model"] != "historical_open_and_close"
            or execution["outcome_policy"] != "missing_exit_stays_unresolved"
            or plan["archive"]["metadata"]["price_basis"] != "raw"
            or plan["archive"]["metadata"]["currency"] != "USD"
            or costs["application"] != "subtract_basis_points_of_each_side_notional"
            or costs["rounding"] != "report_only"
            or any(type(costs[key]) is not int or not 0 <= costs[key] <= 10_000
                   for key in ("entry_bps", "exit_bps"))):
        raise ValueError("unsupported_replay_policy")


@dataclass(frozen=True)
class Leg:
    status: Status
    gross: Decimal | None
    cost: Decimal | None

    @property
    def net(self) -> Decimal | None:
        return None if self.gross is None else self.gross - self.cost

    def record(self) -> dict:
        return {"status": self.status.value, "net_usd_shown_cents": report_usd(self.net, CENT)}


def value_intraday_leg(signal: bool | None, outcome, costs: dict) -> Leg:
    if signal is None:
        return Leg(Status.DATA_GAP, None, None)
    if not signal:
        return Leg(Status.NO_SIGNAL, ZERO, ZERO)
    if outcome is None:
        return Leg(Status.UNRESOLVED, None, None)
    entry, exit_price = outcome.open_price, outcome.close_price
    cost = (entry * costs["entry_bps"] + exit_price * costs["exit_bps"]).scaleb(-4)
    return Leg(Status.VALUED, exit_price - entry, cost)


def leg_totals(legs: list[Leg]) -> dict:
    counts = terminal_counts(leg.status for leg in legs)
    complete = not (counts["data_gap"] or counts["unresolved"])
    gross = sum((leg.gross for leg in legs), ZERO) if complete else None
    costs = sum((leg.cost for leg in legs), ZERO) if complete else None
    net = gross - costs if complete else None
    return dict(status_counts=counts, gross_total_usd=report_usd(gross), cost_total_usd=report_usd(costs),
                net_total_usd=report_usd(net),
                net_per_planned_decision_usd=report_usd(net / len(legs), MEAN_UNIT) if complete else None)


def evaluate(experiment: dict, coverage: dict, stored: dict) -> dict:
    """Consume the exact in-memory revisions used to describe this experiment's coverage."""
    with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
        return _evaluate(experiment, coverage, stored)


def _evaluate(experiment: dict, coverage: dict, stored: dict) -> dict:
    plan = experiment["plan"]
    _check_policy(plan)
    if (coverage["plan_sha256"] != experiment["plan_sha256"]
            or [row["session"] for row in coverage["decisions"]]
            != [row["session"] for row in experiment["decision_population"]]):
        raise ValueError("replay_population_mismatch")
    costs = plan["execution"]["costs"]
    candidates, baselines, records, exact_pairs = [], [], [], []
    paired = Counter()
    for day in coverage["decisions"]:
        signal = None
        baseline_signal = None
        if not day["missing_signal_sessions"]:
            # All sessions in the window are required. The current bar is only read for valuation.
            previous = stored[day["previous_close_session"]].close_price
            lagged = stored[day["lagged_close_session"]].close_price
            signal = previous > lagged
            baseline_signal = True
        outcome = stored.get(day["outcome_session"])
        left = value_intraday_leg(signal, outcome, costs)
        right = value_intraday_leg(baseline_signal, outcome, costs)
        candidates.append(left)
        baselines.append(right)
        difference = None
        result = "unknown"
        if left.net is not None and right.net is not None:
            difference = left.net - right.net
            if difference > 0:
                result = "candidate_higher"
            elif difference < 0:
                result = "baseline_higher"
            else:
                result = "tie"
        paired[result] += 1
        exact_pairs.append([day["session"], report_usd(left.net), report_usd(right.net)])
        records.append(dict(day, candidate_signal=signal, baseline_signal=baseline_signal,
                            candidate=left.record(), baseline=right.record(), paired_result=result,
                            paired_difference_usd_shown_cents=report_usd(difference, CENT)))

    candidate, baseline = leg_totals(candidates), leg_totals(baselines)
    denominator = len(records)
    resolved = denominator - paired["unknown"]
    delta = (Decimal(candidate["net_total_usd"]) - Decimal(baseline["net_total_usd"])
             if resolved == denominator else None)
    wire = json.dumps(exact_pairs, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return dict(
        format="labbet.first-backtest-replay.v1", experiment_version=plan["version"],
        strategy_version=plan["strategy"]["version"], baseline_version=plan["baseline"]["version"],
        mode=plan["mode"], sample_role=plan["sample_role"], plan_sha256=experiment["plan_sha256"],
        archive=plan["archive"], archive_integrity_verified=coverage["archive"]["integrity_verified"],
        database=coverage["database"], calendar_version=plan["calendar"]["version"], cost_model=costs,
        signal_windows_received_by_decision=coverage["signal_windows_received_by_decision"],
        same_snapshot_replay_evidence=coverage["same_snapshot_replay_evidence"],
        revision_refs=coverage["revision_refs"], missing_sessions=coverage["missing_sessions"],
        candidate=candidate, baseline=baseline, planned_decisions=denominator, paired_resolved=resolved,
        comparison=dict(metric=plan["evaluation"]["comparison"]["metric"],
                        status="complete" if delta is not None else "insufficient_evidence",
                        delta_net_total_usd=report_usd(delta),
                        delta_net_per_planned_decision_usd=report_usd(delta / denominator, MEAN_UNIT)
                        if delta is not None else None,
                        counts={key: paired[key] for key in ("candidate_higher", "baseline_higher", "tie", "unknown")}),
        exact_daily_net_pairs_sha256=sha256(wire).hexdigest(),
        rounding=dict(daily_display="USD 0.01 half even", mean_display="USD 0.000000001 half even",
                      totals="exact USD", exact_daily_net_pairs="SHA-256 of compact JSON [session,candidate,baseline] rows, canonical decimal strings"),
        decisions=records,
    )
