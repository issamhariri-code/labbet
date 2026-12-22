"""Bounded retrospective price-only sensitivity; no market/event assumptions."""
from fractions import Fraction
from types import SimpleNamespace
from review.onds_sip_compare import compare
from review.onds_sip_sensitivity import scenario
from strategies.research_signals import price_evidence


def change_summary(delta):
    """Coarse reporting only; every nonzero exact delta still counts as affected."""
    size = abs(delta)
    band = ("at_most_1bp" if size <= Fraction(1,10000) else
            "over_1_to_10bp" if size <= Fraction(1,1000) else "over_10bp")
    return {"direction":"higher" if delta > 0 else "lower",
            "absolute_change_band":band}


def measurements(sessions, rows, warmup):
    compare(sessions, rows, rows)
    if type(warmup) is not int or warmup < 253 or len(rows) <= warmup:
        raise ValueError("insufficient_history")
    bars = []
    for row in rows:
        values = [Fraction(x) * 10**11 for x in row[1:5]]
        if any(x.denominator != 1 for x in values):
            raise ValueError("unsupported_precision")
        bars.append(SimpleNamespace(high=int(values[1]), low=int(values[2]),
                                     close=int(values[3]), volume=row[5]))
    rules = {}
    for i in range(warmup, len(rows)):
        window = bars[i-253:i]
        facts = price_evidence(window)
        facts["return20"] = Fraction(window[-1].close-window[-21].close,window[-21].close)
        for key,value in facts.items():
            rules[(sessions[i].isoformat(),key)] = value
    returns = {row[0].isoformat(): (Fraction(row[4])-Fraction(row[1]))/Fraction(row[1])
               for row in rows}
    return rules, returns


def price_probe(sessions, rows, findings, warmup=253):
    if len(findings) != 8:
        raise ValueError("expected_eight_fields")
    before, base_returns = measurements(sessions, rows, warmup)
    periods = {day.isoformat(): ('warmup' if i < warmup else 'evaluation')
               for i,day in enumerate(sessions)}
    cases = [("all_eight",findings)] + [
        (f["date"]+":"+f["field"],[f]) for f in findings]
    reports = []
    for name, changes in cases:
        alternative = scenario(sessions, rows, changes)
        after, returns = measurements(sessions, alternative, warmup)
        if set(after) != set(before) or set(returns) != set(base_returns):
            raise ValueError("changed_denominator")
        changed = []
        for key in before:
            if before[key] != after[key]:
                item = {"decision_date":key[0],"rule":key[1]}
                if type(before[key]) is Fraction:
                    item.update(change_summary(after[key]-before[key]))
                else:
                    item.update(before=before[key], after=after[key])
                changed.append(item)
        return_changes = [{"observation_date":day,
            **change_summary(returns[day]-base_returns[day]),
            "period":periods[day]}
            for day in base_returns if returns[day] != base_returns[day]]
        reports.append({"case":name,"price_rules":{
            "status":"affected" if changed else "unchanged","changed":changed},
            "daily_return_inputs":{"status":"affected" if return_changes else "unchanged",
                                   "changed":return_changes}})
    return {"scope":"retrospective_price_only","sessions":len(rows),"warmup":warmup,
        "planned_decision_days":len(rows)-warmup,"cases":reports,
        "full_signals":"not_tested","calibrated_estimates":"not_tested",
        "trading_decisions":"not_tested","portfolio_risk":"not_tested",
        "paper_readiness_assessed":False}
