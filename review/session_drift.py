"""Descriptive, paired attribution on previously examined ONDS calendars only."""
from collections import defaultdict
from datetime import date
from decimal import Context, Decimal, localcontext

from review.first_backtest import MEAN_UNIT, leg_totals, report_usd, value_intraday_leg
from strategies.session_drift import VERSION, measure


def selection_effect(months, entries, daily):
    """Expected net for uniform sampling without replacement inside each calendar month."""
    groups = defaultdict(list)
    for month, buy, leg in zip(months, entries, daily, strict=True):
        groups[month].append((buy, leg.net))
    expected = Decimal(0)
    actual = Decimal(0)
    informative = 0
    for group in groups.values():
        count = sum(buy for buy, _ in group)
        informative += 0 < count < len(group)
        expected += sum(net for _, net in group) * count / len(group)
        actual += sum(net for buy, net in group if buy)
    return dict(mixed_months=informative, expected_usd=report_usd(expected, MEAN_UNIT),
                excess_usd=report_usd(actual - expected, MEAN_UNIT) if informative else None)


def evaluate_drift(population, bars, costs):
    """Input is the canonical calendar and bound revisions from the existing loaders."""
    sessions = [day["session"] for day in population]
    if not sessions or sessions != sorted(set(sessions)):
        raise ValueError("invalid_decision_calendar")
    with localcontext(Context(prec=50)):
        return _evaluate(population, bars, costs)


def _evaluate(population, bars, costs):
    legs = {key: [] for key in ("session", "close", "daily", "flat")}
    months, flags, journal = [], [], []
    for day in population:
        session = day["session"]
        if day["outcome_session"] != session:
            raise ValueError("unexpected_exit")
        prior = day["signal_sessions"][-6:]
        signal = measure(date.fromisoformat(session), tuple(map(date.fromisoformat, prior)),
                         tuple(bars.get(key) for key in prior))
        # Read the outcome only after both signals have been fixed.
        outcome = bars.get(session)
        if outcome is not None and outcome.trade_date != date.fromisoformat(session):
            raise ValueError("misdated_outcome")
        choices = (None,) * 4 if signal is None else (signal.candidate, signal.reference, True, False)
        for key, buy in zip(legs, choices, strict=True):
            legs[key].append(value_intraday_leg(buy, outcome, costs))
        months.append(session[:7])
        flags.append(choices[:2])
        journal.append(dict(session=session, intraday_buy=choices[0], close_buy=choices[1],
                            net_usd={key: report_usd(values[-1].net) for key, values in legs.items()}))

    summary = dict(version=VERSION, mode="exploratory_reconstruction", planned=len(population),
                   totals={key: leg_totals(values) for key, values in legs.items()},
                   status="insufficient_evidence", decisions=journal)
    if any(leg.net is None for leg in legs["daily"]):
        return summary
    differences = [a.net - b.net for a, b in zip(legs["session"], legs["close"], strict=True)]
    total = sum(differences)
    extra = [diff for diff, pair in zip(differences, flags) if pair == (True, False)]
    avoided = [diff for diff, pair in zip(differences, flags) if pair == (False, True)]
    summary.update(
        status="complete", session_only=len(extra), close_only=len(avoided),
        session_only_delta_usd=report_usd(sum(extra, Decimal(0))),
        close_only_delta_usd=report_usd(sum(avoided, Decimal(0))),
        delta_usd=report_usd(total), delta_per_decision_usd=report_usd(total / len(flags), MEAN_UNIT),
        min_delta_after_omitting_one_day_usd=report_usd(total - max(differences)),
        monthly_control={name: selection_effect(months, [pair[index] for pair in flags], legs["daily"])
                         for index, name in enumerate(("session", "close"))})
    return summary
