"""DVI-016: grade the frozen predictions — cohorts, observables, timing caveat."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from disruption_index.config import FactorConfig
from disruption_index.paths import DataLayout
from disruption_index.validate import run_backtest
from disruption_index.validate.backtest import (
    TIMING_CAVEAT,
    assign_cohorts,
    close_on_or_after,
    measure_observable,
    run_window,
)

FACTOR = FactorConfig(
    name="ai_screen_work",
    thesis="t",
    falsified_if="f",
    sources=(),
    weights={"I": 0.35, "F": 0.30, "R": 0.20, "X": 0.15},
    evidence={},
    observables=("headcount_reduction", "revenue_per_employee_decline"),
)

CONSTITUENTS = [
    {"ticker": "TRAP", "V": 90.0, "rank": 1, "observable": "headcount_reduction"},
    {"ticker": "MIDD", "V": 55.0, "rank": 2, "observable": "headcount_reduction"},
    {"ticker": "SAFE", "V": 20.0, "rank": 3, "observable": "headcount_reduction"},
]


def bars(ticker: str, start_close: float, end_close: float) -> list[dict]:
    return [
        {"ticker": ticker, "date": "2025-01-02", "close": start_close},
        {"ticker": ticker, "date": "2025-06-30", "close": (start_close + end_close) / 2},
        {"ticker": ticker, "date": "2026-01-02", "close": end_close},
    ]


PRICES = bars("TRAP", 100.0, 70.0) + bars("MIDD", 100.0, 100.0) + bars("SAFE", 100.0, 120.0)


def snapshot(as_of: str) -> dict:
    return {"factor": FACTOR.name, "as_of": as_of, "constituents": CONSTITUENTS}


# ------------------------------------------------------------------- cohorts


def test_cohorts_split_top_and_bottom_by_v() -> None:
    cohorts = assign_cohorts(CONSTITUENTS, fraction=0.33)

    assert cohorts == {"TRAP": "high_V", "MIDD": "mid", "SAFE": "low_V"}


def test_unscored_names_are_not_graded() -> None:
    cohorts = assign_cohorts([*CONSTITUENTS, {"ticker": "GAP", "V": None}])

    assert "GAP" not in cohorts  # never scored, so there is no prediction to grade


def test_entry_price_is_the_first_close_on_or_after_the_snapshot() -> None:
    found = close_on_or_after(bars("TRAP", 100.0, 70.0), "2025-01-01")

    assert found == ("2025-01-02", 100.0)  # snapshots land on non-trading days routinely


# --------------------------------------------------------------- observables


def test_a_headcount_fall_confirms_the_observable() -> None:
    fundamentals = [
        {"ticker": "TRAP", "metric": "employees", "end": "2025-03-31", "value": 54_000},
        {"ticker": "TRAP", "metric": "employees", "end": "2025-12-31", "value": 47_000},
    ]

    status, detail = measure_observable(
        "headcount_reduction", fundamentals, "TRAP", start="2025-01-01", end="2026-01-01"
    )

    assert status == "confirmed"
    assert detail["first"] == 54_000 and detail["last"] == 47_000


def test_a_headcount_rise_contradicts_it() -> None:
    fundamentals = [
        {"ticker": "SAFE", "metric": "employees", "end": "2025-03-31", "value": 10_000},
        {"ticker": "SAFE", "metric": "employees", "end": "2025-12-31", "value": 12_000},
    ]

    status, _ = measure_observable(
        "headcount_reduction", fundamentals, "SAFE", start="2025-01-01", end="2026-01-01"
    )

    assert status == "contradicted"


def test_missing_data_is_unmeasured_not_contradicted() -> None:
    """Absence of evidence must never be recorded as the prediction failing."""
    status, detail = measure_observable(
        "headcount_reduction",
        [{"ticker": "TRAP", "metric": "employees", "end": "2025-03-31", "value": 54_000}],
        "TRAP",
        start="2025-01-01",
        end="2026-01-01",
    )

    assert status == "unmeasured"
    assert "fewer than two" in detail["reason"]


def test_only_periods_inside_the_window_count() -> None:
    fundamentals = [
        {"ticker": "TRAP", "metric": "employees", "end": "2024-03-31", "value": 90_000},
        {"ticker": "TRAP", "metric": "employees", "end": "2025-03-31", "value": 54_000},
    ]

    status, _ = measure_observable(
        "headcount_reduction", fundamentals, "TRAP", start="2025-01-01", end="2026-01-01"
    )

    assert status == "unmeasured"  # the 2024 point predates the prediction


def test_revenue_per_employee_uses_both_series() -> None:
    fundamentals = [
        {"ticker": "TRAP", "metric": "revenue", "end": "2025-03-31", "value": 1_000.0},
        {"ticker": "TRAP", "metric": "employees", "end": "2025-03-31", "value": 100.0},
        {"ticker": "TRAP", "metric": "revenue", "end": "2025-12-31", "value": 900.0},
        {"ticker": "TRAP", "metric": "employees", "end": "2025-12-31", "value": 100.0},
    ]

    status, detail = measure_observable(
        "revenue_per_employee_decline", fundamentals, "TRAP", start="2025-01-01", end="2026-01-01"
    )

    assert status == "confirmed"
    assert (detail["first"], detail["last"]) == (10.0, 9.0)


def test_an_observable_with_no_automated_measure_says_so() -> None:
    status, detail = measure_observable(
        "ai_citing_guidance_cut", [], "TRAP", start="2025-01-01", end="2026-01-01"
    )

    assert status == "unmeasured"
    assert "no automated measure" in detail["reason"]


# ------------------------------------------------------------------- windows


def test_a_window_reports_cohort_returns_and_the_spread() -> None:
    window = run_window(snapshot("2025-01-01"), "2026-01-01", PRICES, [])

    assert window.cohort("high_V").mean_return == pytest.approx(-0.30)
    assert window.cohort("low_V").mean_return == pytest.approx(0.20)
    # Positive spread = the vulnerable cohort lagged, i.e. the index was directionally right.
    assert window.spread == pytest.approx(0.50)


def test_the_index_being_wrong_shows_up_as_a_negative_spread() -> None:
    inverted = bars("TRAP", 100.0, 130.0) + bars("MIDD", 100.0, 100.0) + bars("SAFE", 100.0, 80.0)

    window = run_window(snapshot("2025-01-01"), "2026-01-01", inverted, [])

    assert window.spread < 0  # the report states it plainly rather than hiding it


def test_a_name_with_no_price_history_is_counted_but_not_measured() -> None:
    window = run_window(snapshot("2025-01-01"), "2026-01-01", bars("TRAP", 100.0, 70.0), [])

    low = window.cohort("low_V")
    assert low.names == 1 and low.measured == 0
    assert window.spread is None  # no fabricated comparison


# --------------------------------------------------------------- end to end


def _seed_snapshots(tmp_path: Path, dates: list[str]) -> DataLayout:
    layout = DataLayout.at(tmp_path)
    processed = layout.processed / FACTOR.name
    processed.mkdir(parents=True)
    for stamp in dates:
        (processed / f"index_{stamp}.json").write_text(
            json.dumps(snapshot(stamp)), encoding="utf-8"
        )
    interim = layout.interim / FACTOR.name
    interim.mkdir(parents=True)
    (interim / "prices.jsonl").write_text(
        "\n".join(json.dumps(bar) for bar in PRICES) + "\n", encoding="utf-8"
    )
    (interim / "fundamentals.jsonl").write_text(
        "\n".join(
            json.dumps(row)
            for row in (
                {"ticker": "TRAP", "metric": "employees", "end": "2025-03-31", "value": 54_000},
                {"ticker": "TRAP", "metric": "employees", "end": "2025-12-31", "value": 47_000},
            )
        )
        + "\n",
        encoding="utf-8",
    )
    return layout


def test_one_snapshot_is_not_a_backtest(tmp_path: Path) -> None:
    layout = _seed_snapshots(tmp_path, ["2025-01-01"])

    report = run_backtest(FACTOR, layout)

    assert not report.can_backtest
    assert report.result is None


def test_backtest_runs_over_two_snapshots_and_writes_its_working(tmp_path: Path) -> None:
    layout = _seed_snapshots(tmp_path, ["2025-01-01", "2026-01-01"])

    report = run_backtest(FACTOR, layout)

    assert report.can_backtest and report.result is not None
    (window,) = report.result.windows
    assert (window.start, window.end) == ("2025-01-01", "2026-01-01")
    assert window.spread == pytest.approx(0.50)

    trap = next(h for h in window.holdings if h.ticker == "TRAP")
    assert trap.cohort == "high_V"
    assert trap.observable_status == "confirmed"  # headcount actually fell
    assert trap.total_return == pytest.approx(-0.30)

    payload = json.loads((layout.processed / FACTOR.name / "backtest.json").read_text())
    assert payload["timing_caveat"] == TIMING_CAVEAT
    assert payload["windows"][0]["cohorts"][0]["cohort"] == "high_V"


def test_results_are_reproducible_from_the_stored_snapshots(tmp_path: Path) -> None:
    layout = _seed_snapshots(tmp_path, ["2025-01-01", "2026-01-01"])

    run_backtest(FACTOR, layout)
    first = (layout.processed / FACTOR.name / "backtest.json").read_bytes()
    run_backtest(FACTOR, layout)

    assert (layout.processed / FACTOR.name / "backtest.json").read_bytes() == first


def test_the_timing_caveat_is_always_attached(tmp_path: Path) -> None:
    """A cohort spread over one window is not a verdict, and the report says so (§12)."""
    layout = _seed_snapshots(tmp_path, ["2025-01-01", "2026-01-01"])

    report = run_backtest(FACTOR, layout)

    assert "lag years" in report.result.caveat
    assert "not evidence either way" in report.result.caveat


def test_backtest_ignores_dates_the_snapshot_could_not_have_seen(tmp_path: Path) -> None:
    layout = _seed_snapshots(tmp_path, ["2025-01-01", "2026-01-01"])
    # A bar before the snapshot must never become the entry price.
    (layout.interim / FACTOR.name / "prices.jsonl").write_text(
        "\n".join(
            json.dumps(bar)
            for bar in [{"ticker": "TRAP", "date": "2024-06-01", "close": 500.0}, *PRICES]
        )
        + "\n",
        encoding="utf-8",
    )

    report = run_backtest(FACTOR, layout)

    trap = next(h for h in report.result.windows[0].holdings if h.ticker == "TRAP")
    assert trap.entry_close == 100.0


def test_cli_reports_snapshot_count_before_two_exist(tmp_path: Path) -> None:
    from disruption_index.cli import main

    layout = _seed_snapshots(tmp_path, ["2025-01-01"])
    assert layout.processed.exists()

    code = main(
        [
            "--data-root",
            str(tmp_path),
            "--config-dir",
            "config",
            "backtest",
            "--factor",
            "ai_screen_work",
        ]
    )

    assert code == 0
