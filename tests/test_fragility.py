"""DVI-012: X amplifies the downside and traces back to the filings it came from."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from disruption_index.config import Company, FactorConfig, Universe
from disruption_index.paths import DataLayout
from disruption_index.score.pillars.fragility import components, fragility, latest_metric
from disruption_index.score.plugin import ScoreContext, create_factor


def fact(metric: str, value: float, *, end: str = "2024-12-31", form: str = "10-K") -> dict:
    return {
        "ticker": "TTEC",
        "metric": metric,
        "value": value,
        "end": end,
        "form": form,
        "filed": "2025-02-27",
        "accession": "0001013880-25-000009",
    }


LEVERED = [
    fact("revenue", 1_000.0),
    fact("sg_and_a", 400.0),
    fact("assets", 1_000.0),
    fact("long_term_debt", 500.0),
    fact("debt_current", 100.0),
]
STURDY = [
    fact("revenue", 1_000.0),
    fact("sg_and_a", 60.0),
    fact("assets", 1_000.0),
    fact("long_term_debt", 50.0),
]


def test_latest_reported_value_wins_and_annual_beats_quarterly() -> None:
    facts = [
        fact("revenue", 900.0, end="2023-12-31"),
        fact("revenue", 1_000.0, end="2024-12-31"),
        fact("revenue", 250.0, end="2024-12-31", form="10-Q"),
    ]

    assert latest_metric(facts, "revenue")["value"] == 1_000.0


def test_ratios_saturate_smoothly_around_their_half_point() -> None:
    scores, audit = components(LEVERED)

    assert audit["ratios"]["fixed_cost_to_revenue"] == pytest.approx(0.4)
    assert audit["ratios"]["debt_to_assets"] == pytest.approx(0.6)
    assert scores["operating_leverage"] == pytest.approx(0.4 / (0.4 + 0.6))
    assert scores["debt_leverage"] == pytest.approx(0.5)  # exactly at the half-point
    assert audit["sources"]["debt_leverage"] == ["0001013880-25-000009"]


def test_no_single_axis_can_pin_x_at_one() -> None:
    """A hard cap would make every badly-levered firm identical and erase the rest."""
    extreme = [
        fact("revenue", 1_000.0),
        fact("sg_and_a", 100_000.0),
        fact("assets", 1_000.0),
        fact("long_term_debt", 10.0),
    ]

    result = fragility(extreme)

    assert result.inputs["components"]["operating_leverage"] < 1.0
    assert result.value < 1.0


def test_a_levered_high_fixed_cost_name_is_more_fragile() -> None:
    levered = fragility(LEVERED)
    sturdy = fragility(STURDY)

    assert levered.value > sturdy.value
    assert levered.status == sturdy.status == "ok"


def test_fragilities_compound_rather_than_average() -> None:
    """Two moderate fragilities must exceed either alone — that is the amplification."""
    one = fragility(
        [
            fact("revenue", 1_000.0),
            fact("sg_and_a", 300.0),
            fact("assets", 1_000.0),
            fact("long_term_debt", 60.0),
        ]
    )
    both = fragility(
        [
            fact("revenue", 1_000.0),
            fact("sg_and_a", 300.0),
            fact("assets", 1_000.0),
            fact("long_term_debt", 300.0),
        ]
    )

    assert both.value > one.value
    average = sum(both.inputs["components"].values()) / len(both.inputs["components"])
    assert both.value > average  # compounding, not averaging
    assert both.inputs["combination"] == "1 - product(1 - component)"


def test_customer_concentration_comes_from_reviewed_disclosure() -> None:
    plain = fragility(LEVERED)
    concentrated = fragility(LEVERED, disclosure={"top_customer_share": 0.45})

    assert concentrated.value > plain.value
    assert concentrated.inputs["components"]["customer_concentration"] == pytest.approx(
        0.45 / (0.45 + 0.5)
    )
    assert "customer_concentration" in plain.inputs["missing"]


def test_short_contracts_are_fragile_and_long_backlog_is_not() -> None:
    quarterly = fragility(LEVERED, disclosure={"weighted_contract_months": 3})
    multi_year = fragility(LEVERED, disclosure={"weighted_contract_months": 24})

    assert quarterly.value > multi_year.value
    assert quarterly.inputs["components"]["contract_duration"] == pytest.approx(24 / 27)
    assert multi_year.inputs["components"]["contract_duration"] == pytest.approx(0.5)


def test_missing_components_are_named_not_assumed_benign() -> None:
    result = fragility(LEVERED)

    assert set(result.inputs["missing"]) == {"customer_concentration", "contract_duration"}
    assert result.inputs["components_used"] == 2


def test_one_ratio_is_not_a_fragility_assessment() -> None:
    result = fragility([fact("assets", 1_000.0), fact("long_term_debt", 300.0)])

    assert result.value is None
    assert result.status.startswith("insufficient_components:1<2")


def test_no_fundamentals_yields_no_score() -> None:
    result = fragility([])

    assert result.value is None
    assert result.inputs["components_used"] == 0


def test_half_points_are_configurable_and_recorded() -> None:
    lenient = fragility(LEVERED, config={"half_points": {"debt_leverage": 1.2}})

    assert lenient.inputs["components"]["debt_leverage"] == pytest.approx(0.6 / 1.8)
    assert lenient.inputs["half_points"]["debt_leverage"] == 1.2


def test_plugin_reads_reviewed_disclosure_from_config(tmp_path: Path) -> None:
    layout = DataLayout.at(tmp_path / "data")
    interim = layout.interim / "ai_screen_work"
    interim.mkdir(parents=True)
    (interim / "fundamentals.jsonl").write_text(
        "\n".join(json.dumps(row) for row in LEVERED) + "\n", encoding="utf-8"
    )
    config_dir = tmp_path / "config"
    (config_dir / "disclosure").mkdir(parents=True)
    (config_dir / "disclosure" / "ai_screen_work.json").write_text(
        json.dumps({"TTEC": {"top_customer_share": 0.4, "weighted_contract_months": 6}}),
        encoding="utf-8",
    )
    cfg = FactorConfig(
        name="ai_screen_work",
        thesis="t",
        falsified_if="f",
        sources=(),
        weights={"F": 0.3, "R": 0.2, "I": 0.35, "X": 0.15},
        evidence={},
        observables=("headcount_reduction",),
    )
    universe = Universe(companies=(Company(ticker="TTEC", name="Fixture", core_task="support"),))

    pillars = create_factor(cfg).pillars(
        universe.companies[0], ScoreContext(cfg, universe, layout, config_dir)
    )

    assert pillars["X"].status == "ok"
    assert pillars["X"].inputs["components_used"] == 4
    assert pillars["X"].inputs["missing"] == []
