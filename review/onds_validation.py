"""Evaluate the preregistered ONDS trend challenger and its two shared-calendar references."""
from collections import Counter
from datetime import datetime
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext
from hashlib import sha256
import json

from review.entry_placebo import VERSION as PLACEBO_VERSION, entry_placebo
from review.first_backtest import MEAN_UNIT, leg_totals, report_usd, value_intraday_leg


SIDES = ("challenger", "five_session", "daily")


def paired_summary(challenger, reference):
    deltas = [a.net - b.net for a, b in zip(challenger, reference, strict=True)
              if a.net is not None and b.net is not None]
    count = len(challenger)
    total = sum(deltas, Decimal(0)) if len(deltas) == count else None
    return dict(paired_resolved=len(deltas), unknown=count-len(deltas),
                higher=sum(d > 0 for d in deltas), lower=sum(d < 0 for d in deltas),
                equal=sum(d == 0 for d in deltas), delta_net_total_usd=report_usd(total),
                delta_net_per_planned_decision_usd=report_usd(total/count, MEAN_UNIT) if total is not None else None)


def score_validation(window, binding, bars):
    """Use only the bound old warm-up and new validation revisions in their calendar positions."""
    with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
        return _score(window, binding, bars)


def _score(window, binding, bars):
    design = window["design"]
    population = window["decision_population"]
    if (design["diagnostic"] != PLACEBO_VERSION or len(population) != design["decision_period"]["count"]
            or design["primary_metric"] != "challenger_minus_always_long_net_usd_per_planned_decision"
            or design["coverage"] != "all_30_paired_outcomes_or_insufficient_evidence"):
        raise ValueError("unsupported_validation_policy")
    legs = {key: [] for key in SIDES}
    costs = window["execution"]["costs"]
    seen_by_cutoff = 0
    journal, exact_nets, entry_flags = [], [], []
    counts = Counter()
    attribution = Counter()
    lags = (design["challenger"]["lag_sessions"], window["reference_lag"])
    for day in population:
        window_days = day["signal_sessions"]
        missing = [d for d in window_days if d not in bars]
        if len(window_days) != lags[0]+1 or window_days[-1] >= day["session"]:
            raise ValueError("invalid_price_window")
        signals = (None, None, None)
        in_time = False
        if not missing:
            previous = bars[window_days[-1]].close_price
            signals = tuple(previous > bars[window_days[-1-lag]].close_price for lag in lags) + (True,)
            cutoff = datetime.fromisoformat(day["decision_utc"])
            in_time = all(datetime.fromisoformat(binding["sessions"][d]["received_at"]) <= cutoff for d in window_days)
        seen_by_cutoff += in_time
        outcome = bars.get(day["outcome_session"])
        entry_flags.append(signals[0])
        detail = {}
        for key, buy in zip(SIDES, signals, strict=True):
            leg = value_intraday_leg(buy, outcome, costs)
            legs[key].append(leg)
            detail[key] = dict(signal=buy, **leg.record())
        exact_nets.append([day["session"], *(report_usd(legs[k][-1].net) for k in SIDES)])
        if signals[0] is not None and outcome is not None:
            group = {(True, True): "both", (True, False): "only_20", (False, True): "only_5",
                     (False, False): "neither"}[signals[:2]]
            counts[group] += 1
            attribution[group] += legs["daily"][-1].net
        journal.append(dict(day, missing_inputs=missing, outcome_present=outcome is not None,
                            signal_window_received_by_cutoff=in_time, strategies=detail))
    totals = {k: leg_totals(v) for k, v in legs.items()}
    comparisons = {k: paired_summary(legs["challenger"], legs[k]) for k in ("daily", "five_session")}
    complete = all(v["unknown"] == 0 for v in comparisons.values())
    gates = dict(complete_coverage=complete, positive_challenger_net=None, positive_delta_to_always_long=None,
                 positive_delta_to_five_session_reference=None)
    if set(gates) != set(design["advancement_for_further_research"]):
        raise ValueError("unsupported_advancement_rule")
    if complete:
        gates.update(positive_challenger_net=Decimal(totals["challenger"]["net_total_usd"]) > 0,
                     positive_delta_to_always_long=Decimal(comparisons["daily"]["delta_net_total_usd"]) > 0,
                     positive_delta_to_five_session_reference=Decimal(comparisons["five_session"]["delta_net_total_usd"]) > 0)
    verdict = "insufficient_evidence"
    if complete:
        verdict = "advance_to_separate_research" if all(gates.values()) else "archive_challenger"
    placebo = entry_placebo(tuple(l.net for l in legs["daily"]), tuple(entry_flags), sample_role="validation")
    wire = json.dumps(exact_nets, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return dict(format="labbet.onds-holdout-result.v1", design_version=design["version"],
                design_sha256=window["design_sha256"], base_plan_sha256=design["base_experiment"]["sha256"],
                mode="retrospective_reconstruction", sample_role="chronological_validation",
                calendar_version=window["calendar_version"], planned_decisions=len(population),
                decision_period=design["decision_period"],
                models=dict(challenger=design["challenger"]["version"], five_session=design["reference_strategies"][0],
                            daily=design["reference_strategies"][1]),
                execution=window["execution"], totals=totals, comparisons=comparisons, advancement=gates, verdict=verdict,
                receipt_windows_by_decision=seen_by_cutoff, contemporaneous_snapshots_archived=0,
                diagnostic=placebo, exact_daily_net_triples_sha256=sha256(wire).hexdigest(),
                exact_daily_net_column_order=list(SIDES),
                signal_groups={g: dict(resolved_days=counts[g], daily_net_usd=report_usd(Decimal(attribution[g])))
                               for g in ("both", "only_20", "only_5", "neither")},
                unresolved_attribution_days=len(population)-sum(counts.values()), decisions=journal)
