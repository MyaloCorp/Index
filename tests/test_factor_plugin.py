"""DVI-008: the factor-pluggable seam. A second factor must not touch the engine."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from disruption_index.config import Company, FactorConfig, Universe, load_factor
from disruption_index.paths import DataLayout
from disruption_index.score import run_score
from disruption_index.score.plugin import (
    FactorPlugin,
    PillarResult,
    ScoreContext,
    available_factors,
    composite,
    create_factor,
    rank_percentile,
    register_factor,
)

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config"
WEIGHTS = {"I": 0.35, "F": 0.30, "R": 0.20, "X": 0.15}
UNIVERSE = Universe(
    companies=(
        Company(ticker="TTEC", name="Fixture CX", core_task="support", segment="cxm_bpo"),
        Company(ticker="TASK", name="Fixture Digital", core_task="moderation", segment="cxm_bpo"),
    )
)


def config(name: str = "ai_screen_work", **raw) -> FactorConfig:
    return FactorConfig(
        name=name,
        thesis="t",
        falsified_if="f",
        sources=(),
        weights=WEIGHTS,
        evidence={},
        observables=("headcount_reduction",),
        pillars={"weights": WEIGHTS, **raw.pop("pillars", {})},
        raw=raw,
    )


def full(value: float) -> dict[str, PillarResult]:
    return {p: PillarResult(value, "ok") for p in ("F", "R", "I", "X")}


# ----------------------------------------------------------------- the shared engine


def test_composite_blends_by_configured_weights() -> None:
    value, status = composite(full(1.0), WEIGHTS)

    assert (value, status) == (1.0, "ok")


def test_composite_refuses_when_a_pillar_is_missing() -> None:
    pillars = full(1.0) | {"R": PillarResult(None, "no_revenue_data")}

    value, status = composite(pillars, WEIGHTS)

    # All-or-nothing: re-weighting the pillars that exist would let a company with one
    # measured pillar rank as if the whole thesis had been checked.
    assert value is None
    assert status == "missing:R"


def test_weights_express_the_thesis_i_and_f_dominate() -> None:
    shipped = load_factor("ai_screen_work", REPO_CONFIG).weights

    assert shipped["I"] + shipped["F"] > shipped["R"] + shipped["X"]
    assert shipped["I"] == max(shipped.values())


def test_rank_percentile_keeps_gaps_as_gaps() -> None:
    assert rank_percentile([0.1, 0.5, None, 0.9]) == [0.0, 0.5, None, 1.0]
    assert rank_percentile([None, None]) == [None, None]


# ---------------------------------------------------------------------- the v1 factor


def test_v1_factor_is_registered_and_loaded_from_config() -> None:
    assert "ai_screen_work" in available_factors()
    assert create_factor(load_factor("ai_screen_work", REPO_CONFIG)).name == "ai_screen_work"


def test_unknown_plugin_names_the_registered_ones() -> None:
    with pytest.raises(KeyError, match="ai_screen_work"):
        create_factor(config(name="no_such_factor"))


def test_v1_pillars_report_why_they_are_pending(tmp_path: Path) -> None:
    layout = DataLayout.at(tmp_path)
    plugin = create_factor(config())
    ctx = ScoreContext(config(), UNIVERSE, layout)

    pillars = plugin.pillars(UNIVERSE.companies[0], ctx)

    assert set(pillars) == {"F", "R", "I", "X"}
    assert all(p.value is None for p in pillars.values())
    # With no normalized tables at all, the status names the missing input, not a stub.
    assert pillars["F"].status == "no_exposure_data"
    assert pillars["R"].status == "no_revenue_disclosure"
    assert pillars["I"].status == "no_evidence_corpus"


def test_v1_pillars_use_their_inputs_once_they_exist(tmp_path: Path) -> None:
    layout = DataLayout.at(tmp_path)
    interim = layout.interim / "ai_screen_work"
    interim.mkdir(parents=True)
    (interim / "company_occupation_mix.jsonl").write_text(
        json.dumps(
            {
                "ticker": "TTEC",
                "occupation_key": "soc:43-4051",
                "weight": 1.0,
                "fidelity": "industry",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (interim / "exposure.jsonl").write_text(
        json.dumps(
            {
                "dataset": "aioe",
                "version": "2021.1",
                "occupation_key": "soc:43-4051",
                "percentile": 0.9,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    plugin = create_factor(config())

    pillars = plugin.pillars(UNIVERSE.companies[0], ScoreContext(config(), UNIVERSE, layout))

    # F is computed now (DVI-009); the others still name the input they are waiting on.
    assert pillars["F"].status == "ok"
    assert pillars["F"].inputs["fidelity"] == "industry"
    assert pillars["F"].inputs["raw_severity"] == 0.9
    # R reads the same mix at industry fidelity: the one occupation is above threshold.
    assert (pillars["R"].value, pillars["R"].status) == (1.0, "ok")
    assert pillars["R"].inputs["fidelity"] == "industry"


def test_observable_is_only_promised_when_the_data_supports_it(tmp_path: Path) -> None:
    layout = DataLayout.at(tmp_path)
    interim = layout.interim / "ai_screen_work"
    interim.mkdir(parents=True)
    (interim / "fundamentals.jsonl").write_text(
        "\n".join(
            json.dumps({"ticker": "TTEC", "metric": metric}) for metric in ("revenue", "employees")
        )
        + "\n",
        encoding="utf-8",
    )
    plugin = create_factor(config())
    ctx = ScoreContext(config(), UNIVERSE, layout)

    assert plugin.observable(UNIVERSE.companies[0], ctx) == "revenue_per_employee_decline"
    assert plugin.observable(UNIVERSE.companies[1], ctx) is None  # no data for TASK


# ------------------------------------------------------- a second factor, engine untouched


class StubFactor(FactorPlugin):
    """A whole second factor: a plugin class and a config. No engine edit anywhere."""

    name = "robot_warehouse"

    def __init__(self, config: FactorConfig) -> None:
        self.config = config

    def pillars(self, company: Company, ctx: ScoreContext) -> Mapping[str, PillarResult]:
        base = {"TTEC": 0.8, "TASK": 0.2}[company.ticker]
        return {p: PillarResult(base, "ok") for p in ("F", "R", "I", "X")}

    def observable(self, company: Company, ctx: ScoreContext) -> str | None:
        return "headcount_reduction"


@register_factor("robot_warehouse")
def _stub_factory(config: FactorConfig) -> FactorPlugin:
    return StubFactor(config)


def test_a_second_factor_scores_through_the_same_engine(tmp_path: Path) -> None:
    layout = DataLayout.at(tmp_path)
    cfg = config(name="robot_warehouse", plugin="robot_warehouse")

    out = run_score(cfg, UNIVERSE, layout)

    rows = {r["ticker"]: r for r in (json.loads(x) for x in out.read_text().splitlines() if x)}
    assert rows["TTEC"]["V"] == pytest.approx(80.0)  # 0-100 (DVI-013)
    assert rows["TTEC"]["rank"] == 1
    assert rows["TASK"]["rank"] == 2
    assert rows["TTEC"]["status"] == "ok"
    assert rows["TTEC"]["observable"] == "headcount_reduction"
    assert rows["TTEC"]["factor"] == "robot_warehouse"


def test_rank_normalisation_is_applied_by_the_engine_not_the_plugin(tmp_path: Path) -> None:
    layout = DataLayout.at(tmp_path)
    cfg = config(
        name="robot_warehouse",
        plugin="robot_warehouse",
        pillars={"normalization": "rank_percentile"},
    )

    out = run_score(cfg, UNIVERSE, layout)

    rows = {r["ticker"]: r for r in (json.loads(x) for x in out.read_text().splitlines() if x)}
    assert rows["TTEC"]["pillars"]["F"] == 1.0  # ranked across the universe
    assert rows["TASK"]["pillars"]["F"] == 0.0
    assert rows["TTEC"]["pillar_inputs"]["F"]["raw_value"] == 0.8  # raw value kept for audit
