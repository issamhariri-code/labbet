"""Same-count random entry dates for the frozen ONDS studies."""
from collections import Counter
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext
from random import Random


VERSION = "onds-entry-placebo-v1"
SEED = 20261211
DRAWS = 1000


def entry_placebo(baseline_nets: tuple[Decimal | None, ...], signals: tuple[bool | None, ...],
                  *, sample_role: str = "development") -> dict:
    """Hold instrument, number of buys, exit and costs fixed while randomizing entry dates."""
    if not baseline_nets or len(baseline_nets) != len(signals):
        raise ValueError("the two inputs must cover the same nonempty population")
    if any(v is not None and (type(v) is not Decimal or not v.is_finite()) for v in baseline_nets):
        raise ValueError("expected finite Decimal net outcomes")
    if any(v is not None and type(v) is not bool for v in signals):
        raise ValueError("expected boolean entry decisions")
    if sample_role not in {"development", "validation"}:
        raise ValueError("unrecognized diagnostic sample role")
    size = len(signals)
    metadata = dict(version=VERSION, mode=f"{sample_role}_diagnostic", planned_decisions=size,
                    seed=SEED, planned_draws=DRAWS, quantile_method="nearest_rank")
    if None in signals or None in baseline_nets:
        return dict(metadata, status="insufficient_evidence", completed_draws=0)
    with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
        count = sum(signals)
        observed = sum((v for v, buy in zip(baseline_nets, signals, strict=True) if buy), Decimal(0))
        rng = Random(SEED)
        totals = sorted(sum((baseline_nets[i] for i in rng.sample(range(size), count)), Decimal(0))
                        for _ in range(DRAWS))
        counts = Counter("below" if n < observed else "above" if n > observed else "equal" for n in totals)
        numerator = sum(baseline_nets, Decimal(0)) * count
        expected = numerator / size
        mean_unit = Decimal("0.000000001")

        def amount(v: Decimal) -> str:
            return format(v.normalize(), "f") if v else "0"

        return dict(metadata, status="complete", completed_draws=len(totals), buy_days=count,
                    candidate_total_usd=amount(observed),
                    uniform_expected_numerator_usd=amount(numerator), uniform_expected_denominator=size,
                    uniform_expected_total_usd=format(expected.quantize(mean_unit), "f"),
                    candidate_minus_expected_usd=format((observed - expected).quantize(mean_unit), "f"),
                    quantiles_total_usd={str(p): amount(totals[(p * DRAWS + 99) // 100 - 1]) for p in (5, 50, 95)},
                    control_counts={k: counts[k] for k in ("below", "equal", "above")})
