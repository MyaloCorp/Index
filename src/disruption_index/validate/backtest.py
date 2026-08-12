"""Stage 5b — thesis-tracking backtest (DVI-016).

The index is a set of falsifiable predictions, not a static opinion. This grades them:
take each dated snapshot, look forward to what actually happened, and report whether the
high-V cohort underperformed the low-V cohort — and whether each company's *stated
observable* actually showed up.

Two things this deliberately does not do:

* **It does not decide the thesis is right.** A cohort spread over one quarter is noise.
  The report carries an explicit timing caveat (§12): the index flags structural
  vulnerability, and realisation can lag by years. A negative early read is not
  falsification, and a positive one is not vindication.
* **It does not look at data the snapshot could not have seen.** Every measurement window
  starts at the snapshot date. That is the whole point of dating snapshots, and it is why
  the backtest reads `data/processed/` rather than recomputing scores.

Outputs are structured for what comes next (§11): cohort tables feed pillar-weight
learning, and the per-name pairing of a high-V short with a low-V comparable is the
hand-off to pair construction.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_COHORT_FRACTION = 0.33
TIMING_CAVEAT = (
    "The index flags structural vulnerability, not timing. Realisation can lag years "
    "(§12); a cohort spread measured over a few quarters is not evidence either way."
)


@dataclass(frozen=True, slots=True)
class Holding:
    ticker: str
    V: float
    rank: int | None
    observable: str
    cohort: str
    entry_close: float | None = None
    exit_close: float | None = None
    total_return: float | None = None
    observable_status: str = "unmeasured"
    """`confirmed`, `contradicted`, or `unmeasured` — never assumed."""
    observable_detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CohortResult:
    cohort: str
    names: int
    measured: int
    mean_return: float | None
    median_return: float | None


@dataclass(frozen=True, slots=True)
class WindowResult:
    start: str
    end: str
    holdings: tuple[Holding, ...]
    cohorts: tuple[CohortResult, ...]
    spread: float | None
    """low-V mean return minus high-V mean return. Positive = the index was directionally
    right (the vulnerable cohort lagged)."""

    def cohort(self, name: str) -> CohortResult | None:
        return next((c for c in self.cohorts if c.cohort == name), None)


@dataclass(frozen=True, slots=True)
class BacktestResult:
    factor: str
    windows: tuple[WindowResult, ...]
    caveat: str = TIMING_CAVEAT

    @property
    def ran(self) -> bool:
        return bool(self.windows)

    def as_dict(self) -> dict[str, Any]:
        return {
            "factor": self.factor,
            "timing_caveat": self.caveat,
            "windows": [
                {
                    "start": window.start,
                    "end": window.end,
                    "spread": window.spread,
                    "cohorts": [
                        {
                            "cohort": c.cohort,
                            "names": c.names,
                            "measured": c.measured,
                            "mean_return": c.mean_return,
                            "median_return": c.median_return,
                        }
                        for c in window.cohorts
                    ],
                    "holdings": [
                        {
                            "ticker": h.ticker,
                            "V": h.V,
                            "rank": h.rank,
                            "cohort": h.cohort,
                            "observable": h.observable,
                            "observable_status": h.observable_status,
                            "observable_detail": h.observable_detail,
                            "entry_close": h.entry_close,
                            "exit_close": h.exit_close,
                            "total_return": h.total_return,
                        }
                        for h in window.holdings
                    ],
                }
                for window in self.windows
            ],
        }


def assign_cohorts(
    constituents: Sequence[Mapping[str, Any]], *, fraction: float = DEFAULT_COHORT_FRACTION
) -> dict[str, str]:
    """Top fraction by V is `high_V`, bottom fraction `low_V`, the rest `mid`."""
    scored = sorted(
        (
            (str(row.get("ticker")), float(row["V"]))
            for row in constituents
            if row.get("V") is not None
        ),
        key=lambda item: (-item[1], item[0]),
    )
    if not scored:
        return {}
    size = max(1, int(len(scored) * fraction))
    cohorts = {ticker: "mid" for ticker, _ in scored}
    for ticker, _ in scored[:size]:
        cohorts[ticker] = "high_V"
    for ticker, _ in scored[-size:]:
        # With a tiny universe the same name can be both ends; high_V wins, because that
        # is the prediction being graded.
        cohorts.setdefault(ticker, "low_V")
        if cohorts[ticker] != "high_V":
            cohorts[ticker] = "low_V"
    return cohorts


def close_on_or_after(bars: Sequence[Mapping[str, Any]], day: str) -> tuple[str, float] | None:
    """First close at or after `day` — snapshots land on non-trading days routinely."""
    for bar in sorted(bars, key=lambda b: str(b.get("date", ""))):
        if str(bar.get("date", "")) >= day and bar.get("close") is not None:
            return str(bar["date"]), float(bar["close"])
    return None


def measure_observable(
    observable: str,
    fundamentals: Sequence[Mapping[str, Any]],
    ticker: str,
    *,
    start: str,
    end: str,
) -> tuple[str, dict[str, Any]]:
    """Did the stated observable actually show up between the snapshots?

    Only metrics reported *within* the window count, and a metric with fewer than two
    observations is `unmeasured` — not `contradicted`. Absence of data is not evidence
    that the prediction failed.
    """
    metric = {
        "revenue_per_employee_decline": ("revenue", "employees"),
        "headcount_reduction": ("employees",),
        "gross_margin_compression": ("gross_profit", "revenue"),
        "contract_churn": ("revenue",),
        "ai_citing_guidance_cut": (),
    }.get(observable, ())
    if not metric:
        return "unmeasured", {"reason": f"no automated measure for {observable!r}"}

    series: dict[str, list[tuple[str, float]]] = {}
    for row in fundamentals:
        if row.get("ticker") != ticker or row.get("metric") not in metric:
            continue
        period = str(row.get("end", ""))
        if not (start <= period <= end):
            continue
        series.setdefault(str(row["metric"]), []).append((period, float(row["value"])))

    for name in metric:
        points = sorted(series.get(name, []))
        if len(points) < 2:
            return "unmeasured", {"reason": f"fewer than two {name} observations in window"}

    if observable == "revenue_per_employee_decline":
        first, last = _ratio_endpoints(series["revenue"], series["employees"])
        if first is None or last is None:
            return "unmeasured", {"reason": "revenue and employees not reported together"}
        return (
            ("confirmed" if last < first else "contradicted"),
            {"first": round(first, 4), "last": round(last, 4)},
        )

    if observable == "gross_margin_compression":
        first, last = _ratio_endpoints(series["gross_profit"], series["revenue"])
        if first is None or last is None:
            return "unmeasured", {"reason": "gross profit and revenue not reported together"}
        return (
            ("confirmed" if last < first else "contradicted"),
            {"first": round(first, 4), "last": round(last, 4)},
        )

    name = metric[0]
    points = sorted(series[name])
    first_value, last_value = points[0][1], points[-1][1]
    fell = last_value < first_value
    return (
        ("confirmed" if fell else "contradicted"),
        {"metric": name, "first": first_value, "last": last_value},
    )


def _ratio_endpoints(
    numerator: Sequence[tuple[str, float]], denominator: Sequence[tuple[str, float]]
) -> tuple[float | None, float | None]:
    denominators = dict(denominator)
    pairs = [
        (period, value / denominators[period])
        for period, value in sorted(numerator)
        if denominators.get(period)
    ]
    if len(pairs) < 2:
        return None, None
    return pairs[0][1], pairs[-1][1]


def run_window(
    start_payload: Mapping[str, Any],
    end_date: str,
    prices: Sequence[Mapping[str, Any]],
    fundamentals: Sequence[Mapping[str, Any]],
    *,
    cohort_fraction: float = DEFAULT_COHORT_FRACTION,
) -> WindowResult:
    start = str(start_payload.get("as_of", ""))
    constituents = list(start_payload.get("constituents") or [])
    cohorts = assign_cohorts(constituents, fraction=cohort_fraction)

    bars_by_ticker: dict[str, list[Mapping[str, Any]]] = {}
    for bar in prices:
        bars_by_ticker.setdefault(str(bar.get("ticker")), []).append(bar)

    holdings: list[Holding] = []
    for row in constituents:
        ticker = str(row.get("ticker"))
        if row.get("V") is None:
            continue
        bars = bars_by_ticker.get(ticker, [])
        entry = close_on_or_after(bars, start)
        exit_ = close_on_or_after(bars, end_date) or _last_close(bars)
        total_return = None
        if entry and exit_ and entry[1]:
            total_return = round(exit_[1] / entry[1] - 1.0, 8)

        status, detail = measure_observable(
            str(row.get("observable", "")), fundamentals, ticker, start=start, end=end_date
        )
        holdings.append(
            Holding(
                ticker=ticker,
                V=float(row["V"]),
                rank=row.get("rank"),
                observable=str(row.get("observable", "")),
                cohort=cohorts.get(ticker, "mid"),
                entry_close=entry[1] if entry else None,
                exit_close=exit_[1] if exit_ else None,
                total_return=total_return,
                observable_status=status,
                observable_detail=detail,
            )
        )

    results = tuple(_summarise(holdings, name) for name in ("high_V", "mid", "low_V"))
    high = next((c for c in results if c.cohort == "high_V"), None)
    low = next((c for c in results if c.cohort == "low_V"), None)
    spread = (
        round(low.mean_return - high.mean_return, 8)
        if high and low and high.mean_return is not None and low.mean_return is not None
        else None
    )
    return WindowResult(
        start=start,
        end=end_date,
        holdings=tuple(sorted(holdings, key=lambda h: (-h.V, h.ticker))),
        cohorts=results,
        spread=spread,
    )


def _last_close(bars: Sequence[Mapping[str, Any]]) -> tuple[str, float] | None:
    ordered = [b for b in sorted(bars, key=lambda b: str(b.get("date", ""))) if b.get("close")]
    return (str(ordered[-1]["date"]), float(ordered[-1]["close"])) if ordered else None


def _summarise(holdings: Sequence[Holding], cohort: str) -> CohortResult:
    members = [h for h in holdings if h.cohort == cohort]
    returns = sorted(h.total_return for h in members if h.total_return is not None)
    if not returns:
        return CohortResult(cohort, len(members), 0, None, None)
    middle = len(returns) // 2
    median = returns[middle] if len(returns) % 2 else (returns[middle - 1] + returns[middle]) / 2
    return CohortResult(
        cohort=cohort,
        names=len(members),
        measured=len(returns),
        mean_return=round(sum(returns) / len(returns), 8),
        median_return=round(median, 8),
    )
