"""DVI-010: R in [0,1], sharpest disclosure wins, tier recorded."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from disruption_index.config import Company, FactorConfig, Universe
from disruption_index.paths import DataLayout
from disruption_index.score.pillars.revenue_at_risk import (
    exposed_occupations,
    revenue_at_risk,
    share_from_segments,
)
from disruption_index.score.plugin import ScoreContext, create_factor

EXPOSURE = [
    {"dataset": "aioe", "occupation_key": "soc:43-4051", "percentile": 0.95},  # exposed
    {"dataset": "aioe", "occupation_key": "soc:43-3031", "percentile": 0.80},  # exposed
    {"dataset": "aioe", "occupation_key": "soc:11-1021", "percentile": 0.20},  # not
]


def mix(fidelity: str = "industry") -> list[dict[str, object]]:
    return [
        {"occupation_key": "soc:43-4051", "weight": 0.5, "fidelity": fidelity, "source": "src"},
        {"occupation_key": "soc:43-3031", "weight": 0.2, "fidelity": fidelity, "source": "src"},
        {"occupation_key": "soc:11-1021", "weight": 0.3, "fidelity": fidelity, "source": "src"},
    ]


def test_exposed_set_follows_the_configured_threshold() -> None:
    assert exposed_occupations(EXPOSURE, threshold=0.7) == {"soc:43-4051", "soc:43-3031"}
    assert exposed_occupations(EXPOSURE, threshold=0.9) == {"soc:43-4051"}


def test_industry_tier_gives_a_prior_in_zero_to_one() -> None:
    result = revenue_at_risk(mix(), EXPOSURE)

    assert result.status == "ok"
    assert 0.0 <= result.value <= 1.0
    assert result.value == pytest.approx(0.7)  # 0.5 + 0.2 of the mix is exposed
    assert result.inputs["fidelity"] == "industry"
    assert result.inputs["basis"] == "labour_share_proxy"
    assert result.inputs["exposed_percentile_threshold"] == 0.7


def test_workforce_tier_is_labelled_as_such() -> None:
    result = revenue_at_risk(mix("workforce"), EXPOSURE)

    assert result.inputs["fidelity"] == "workforce"
    # The proxy is stated on the row, not assumed silently.
    assert "labour share" in result.inputs["assumption"]


def test_segment_disclosure_overrides_the_coarser_prior() -> None:
    segments = [
        {"name": "Digital support", "revenue": 800, "exposed": True},
        {"name": "Consulting", "revenue": 200, "exposed": False},
    ]

    result = revenue_at_risk(mix(), EXPOSURE, segments=segments)

    assert result.value == pytest.approx(0.8)  # measured revenue, not the 0.7 prior
    assert result.inputs["fidelity"] == "segment"
    assert result.inputs["basis"] == "segment_revenue"
    assert result.inputs["segment_revenue_exposed"] == 800


def test_partially_exposed_segments_are_not_rounded_to_all_or_none() -> None:
    value, detail = share_from_segments(
        [
            {"name": "Support", "revenue": 500, "exposed": 0.6},
            {"name": "Field services", "revenue": 500, "exposed": 0.0},
        ]
    )

    assert value == pytest.approx(0.3)
    assert detail["segments"][0]["exposed_share"] == 0.6


def test_threshold_change_moves_r_and_is_recorded() -> None:
    strict = revenue_at_risk(mix(), EXPOSURE, config={"exposed_percentile": 0.9})

    assert strict.value == pytest.approx(0.5)
    assert strict.inputs["exposed_percentile_threshold"] == 0.9


def test_no_mix_and_no_segments_yields_no_score() -> None:
    result = revenue_at_risk([], EXPOSURE)

    assert result.value is None
    assert result.status == "no_revenue_disclosure"


def test_no_exposure_data_yields_no_score() -> None:
    result = revenue_at_risk(mix(), [])

    assert result.value is None
    assert result.status == "no_exposure_data"


def test_plugin_reads_reviewed_segments_from_config(tmp_path: Path) -> None:
    """Segment revenue cannot come from company-facts, so it arrives as a reviewed file."""
    layout = DataLayout.at(tmp_path / "data")
    interim = layout.interim / "ai_screen_work"
    interim.mkdir(parents=True)
    (interim / "company_occupation_mix.jsonl").write_text(
        "\n".join(json.dumps({"ticker": "TTEC", **row}) for row in mix()) + "\n", encoding="utf-8"
    )
    (interim / "exposure.jsonl").write_text(
        "\n".join(json.dumps(row) for row in EXPOSURE) + "\n", encoding="utf-8"
    )
    config_dir = tmp_path / "config"
    (config_dir / "segments").mkdir(parents=True)
    (config_dir / "segments" / "ai_screen_work.json").write_text(
        json.dumps(
            {
                "TTEC": [
                    {"name": "BPO", "revenue": 900, "exposed": True},
                    {"name": "Other", "revenue": 100, "exposed": False},
                ]
            }
        ),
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

    plugin = create_factor(cfg)
    pillars = plugin.pillars(universe.companies[0], ScoreContext(cfg, universe, layout, config_dir))

    assert pillars["R"].value == pytest.approx(0.9)
    assert pillars["R"].inputs["fidelity"] == "segment"
