"""DVI-013: V = 100 x normalize(weighted blend), ranked, reproducible, config-driven."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from disruption_index.config import Company, FactorConfig, Universe
from disruption_index.paths import DataLayout
from disruption_index.score import run_score
from disruption_index.score.composite import composite_index, weight_provenance
from disruption_index.score.plugin import PillarResult

WEIGHTS = {"I": 0.35, "F": 0.30, "R": 0.20, "X": 0.15}


def pillars(f: float, r: float, i: float, x: float) -> dict[str, PillarResult]:
    return {
        "F": PillarResult(f, "ok"),
        "R": PillarResult(r, "ok"),
        "I": PillarResult(i, "ok"),
        "X": PillarResult(x, "ok"),
    }


UNIVERSE_SCORES = [
    ("TTEC", pillars(0.9, 0.8, 0.9, 0.6)),
    ("TASK", pillars(0.5, 0.4, 0.3, 0.5)),
    ("SOFT", pillars(0.8, 0.7, 0.1, 0.2)),  # exposed industry, but can resell
]


def test_v_is_the_weighted_blend_on_a_0_100_scale() -> None:
    rows = {row.ticker: row for row in composite_index(UNIVERSE_SCORES, WEIGHTS)}

    expected = 100 * (0.30 * 0.9 + 0.20 * 0.8 + 0.35 * 0.9 + 0.15 * 0.6)
    assert pytest.approx(expected) == rows["TTEC"].V
    assert 0 <= rows["TTEC"].V <= 100
    assert rows["TTEC"].blend == pytest.approx(expected / 100)


def test_pillar_contributions_show_what_drove_the_score() -> None:
    (row,) = [r for r in composite_index(UNIVERSE_SCORES, WEIGHTS) if r.ticker == "TTEC"]

    assert row.contributions["I"] == pytest.approx(0.315)
    assert sum(row.contributions.values()) == pytest.approx(row.blend)


def test_ranking_puts_the_trapped_incumbent_above_the_reseller() -> None:
    rows = {row.ticker: row for row in composite_index(UNIVERSE_SCORES, WEIGHTS)}

    assert rows["TTEC"].rank == 1
    assert rows["SOFT"].rank > rows["TASK"].rank or rows["SOFT"].V < rows["TTEC"].V
    assert [r.rank for r in composite_index(UNIVERSE_SCORES, WEIGHTS)] == [1, 3, 2]


def test_unscored_companies_are_kept_but_unranked() -> None:
    partial = [
        *UNIVERSE_SCORES,
        ("GAP", {**pillars(0.9, 0.9, 0.9, 0.9), "R": PillarResult(None, "no_revenue_disclosure")}),
    ]

    rows = {row.ticker: row for row in composite_index(partial, WEIGHTS)}

    assert rows["GAP"].V is None
    assert rows["GAP"].rank is None  # not assessed, so it has no place in the ordering
    assert rows["GAP"].status == "missing:R"
    assert rows["TTEC"].rank == 1


def test_changing_weights_re_ranks_deterministically_with_no_code_change() -> None:
    i_heavy = composite_index(UNIVERSE_SCORES, {"I": 0.7, "F": 0.1, "R": 0.1, "X": 0.1})
    f_heavy = composite_index(UNIVERSE_SCORES, {"I": 0.1, "F": 0.7, "R": 0.1, "X": 0.1})

    i_ranks = {r.ticker: r.rank for r in i_heavy}
    f_ranks = {r.ticker: r.rank for r in f_heavy}

    assert i_ranks["SOFT"] == 3  # can resell: I dominates, so it sinks
    assert f_ranks["SOFT"] == 2  # exposure dominates: it rises
    assert i_ranks != f_ranks


def test_identical_inputs_give_identical_output() -> None:
    first = composite_index(UNIVERSE_SCORES, WEIGHTS)
    second = composite_index(UNIVERSE_SCORES, WEIGHTS)

    assert [(r.ticker, r.V, r.rank) for r in first] == [(r.ticker, r.V, r.rank) for r in second]


def test_ties_break_on_ticker_so_ranking_is_stable() -> None:
    tied = [("BBB", pillars(0.5, 0.5, 0.5, 0.5)), ("AAA", pillars(0.5, 0.5, 0.5, 0.5))]

    rows = {row.ticker: row.rank for row in composite_index(tied, WEIGHTS)}

    assert rows == {"AAA": 1, "BBB": 2}


def test_scale_normalization_keeps_v_comparable_across_universes() -> None:
    """The backtest compares a company to its own past, so V must not depend on peers."""
    alone = composite_index([UNIVERSE_SCORES[0]], WEIGHTS)
    crowded = composite_index(UNIVERSE_SCORES, WEIGHTS)

    assert pytest.approx(crowded[0].V) == alone[0].V


def test_rank_normalization_is_opt_in_and_recorded() -> None:
    ranked = composite_index(UNIVERSE_SCORES, WEIGHTS, normalization="rank_percentile")

    rows = {row.ticker: row for row in ranked}
    assert rows["TTEC"].V == 100.0  # top of this universe, not an absolute claim
    assert rows["TASK"].V == 0.0
    assert all(row.normalization == "rank_percentile" for row in ranked)


def test_minmax_normalization_stretches_the_spread() -> None:
    rows = {r.ticker: r for r in composite_index(UNIVERSE_SCORES, WEIGHTS, normalization="minmax")}

    assert rows["TTEC"].V == 100.0
    assert rows["TASK"].V == 0.0
    assert 0 < rows["SOFT"].V < 100


def test_unknown_normalization_falls_back_to_scale() -> None:
    rows = composite_index(UNIVERSE_SCORES, WEIGHTS, normalization="astrology")

    assert all(row.normalization == "scale" for row in rows)


def test_weights_are_published_as_priors_not_findings() -> None:
    provenance = weight_provenance(WEIGHTS, {"composite_normalization": "scale"})

    assert provenance["weights_sum"] == 1.0
    assert provenance["weights_status"] == "prior_pending_backtest"
    assert "config/factors" in provenance["weights_source"]


def test_scoring_writes_the_weights_beside_the_ranking(tmp_path: Path) -> None:
    layout = DataLayout.at(tmp_path / "data")
    cfg = FactorConfig(
        name="ai_screen_work",
        thesis="t",
        falsified_if="f",
        sources=(),
        weights=WEIGHTS,
        evidence={},
        observables=("headcount_reduction",),
        pillars={"weights": WEIGHTS},
    )
    universe = Universe(companies=(Company(ticker="TTEC", name="Fixture", core_task="support"),))

    out = run_score(cfg, universe, layout, str(tmp_path / "config"))
    first = out.read_bytes()
    run_score(cfg, universe, layout, str(tmp_path / "config"))

    assert out.read_bytes() == first  # reproducible run-over-run
    weights = json.loads((out.parent / "weights.json").read_text())
    assert weights["weights"]["I"] == 0.35
