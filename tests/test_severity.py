"""DVI-009: F is exposure-weighted severity, discounted by secular-vs-transient."""

from __future__ import annotations

import pytest

from disruption_index.score.pillars.severity import (
    decompose_trend,
    factor_severity,
    quarter_of,
    severity,
)

MIX = [
    {"ticker": "TTEC", "occupation_key": "soc:43-4051", "weight": 0.6, "fidelity": "industry"},
    {"ticker": "TTEC", "occupation_key": "soc:43-3031", "weight": 0.3, "fidelity": "industry"},
    {"ticker": "TTEC", "occupation_key": "soc:11-1021", "weight": 0.1, "fidelity": "industry"},
]
EXPOSURE = [
    {"dataset": "aioe", "version": "2021.1", "occupation_key": "soc:43-4051", "percentile": 1.0},
    {"dataset": "aioe", "version": "2021.1", "occupation_key": "soc:43-3031", "percentile": 0.8},
    {"dataset": "aioe", "version": "2021.1", "occupation_key": "soc:11-1021", "percentile": 0.2},
]


def impact(quarters: list[str], keyword: str = "headcount reduction") -> list[dict[str, str]]:
    return [{"filed": q, "keyword": keyword} for q in quarters]


# ------------------------------------------------------------------------ severity


def test_severity_is_the_mix_weighted_exposure() -> None:
    value, audit = severity(MIX, EXPOSURE)

    assert value == pytest.approx(0.6 * 1.0 + 0.3 * 0.8 + 0.1 * 0.2)
    assert audit["exposure_dataset"] == "aioe"
    assert audit["exposure_versions"] == {"aioe": "2021.1"}  # traces to a pinned release
    assert audit["fidelity"] == "industry"
    assert audit["matched_weight"] == 1.0


def test_thin_exposure_coverage_yields_no_score_rather_than_an_extrapolation() -> None:
    thin = [MIX[0] | {"occupation_key": "soc:99-9999"}, MIX[1], MIX[2]]

    value, audit = severity(thin, EXPOSURE, min_coverage=0.5)

    assert value is None
    assert audit["reason"] == "exposure_coverage_below_0.5"
    assert audit["matched_weight"] == pytest.approx(0.4)


def test_no_exposure_data_is_reported_not_zero() -> None:
    value, audit = severity(MIX, [])

    assert value is None
    assert audit["reason"] == "no_exposure_data"


# --------------------------------------------------------------- secular vs transient


def test_quarter_bucketing() -> None:
    assert quarter_of("2025-08-06") == "2025Q3"
    assert quarter_of("2025-01-31") == "2025Q1"


def test_a_durable_trend_keeps_full_weight() -> None:
    spread = impact(
        [
            "2024-01-15",
            "2024-04-15",
            "2024-07-15",
            "2024-10-15",
            "2025-01-15",
            "2025-04-15",
            "2025-07-15",
            "2025-10-15",
        ]
    )

    trend = decompose_trend(spread, window_quarters=8)

    assert trend.quarters_with_impact == 8
    assert trend.secular_share == 1.0
    assert trend.discount == 1.0
    assert trend.basis == "impact_evidence"


def test_a_hype_spike_is_damped_even_with_more_mentions() -> None:
    """Same evidence count, one quarter. Volume is not persistence."""
    spike = impact(["2025-07-01"] * 8)
    spread = impact(["2024-01-15", "2024-04-15", "2024-07-15", "2024-10-15"])

    spike_trend = decompose_trend(spike, window_quarters=8)
    spread_trend = decompose_trend(spread, window_quarters=8)

    assert spike_trend.impact_mentions == spread_trend.impact_mentions * 2
    assert spike_trend.discount < spread_trend.discount
    assert spike_trend.discount == pytest.approx(0.5 + 0.5 * (1 / 8), abs=1e-6)


def test_capability_headlines_alone_cannot_carry_f() -> None:
    capability = [{"filed": f"2025-0{m}-01", "keyword": "generative AI"} for m in (1, 4, 7)]

    trend = decompose_trend(capability, window_quarters=8)

    assert trend.impact_mentions == 0
    assert trend.capability_mentions == 3
    assert trend.basis == "capability_only"
    assert trend.discount == 0.5  # the damped floor — a benchmark is not adoption


def test_no_evidence_falls_back_to_the_damped_floor() -> None:
    trend = decompose_trend([], window_quarters=8)

    assert trend.basis == "no_evidence"
    assert trend.discount == 0.5


# ------------------------------------------------------------------- F, end to end


def test_f_multiplies_severity_by_the_discount_and_records_the_derivation() -> None:
    evidence = impact(["2024-01-15", "2024-04-15", "2024-07-15", "2024-10-15"])

    result = factor_severity(MIX, EXPOSURE, evidence)

    assert result.status == "ok"
    assert result.value == pytest.approx(0.86 * 0.75, abs=1e-6)
    assert result.inputs["raw_severity"] == pytest.approx(0.86)
    assert result.inputs["discount_basis"] == "impact_evidence"
    assert result.inputs["quarters_with_impact"] == 4
    assert result.inputs["exposure_versions"] == {"aioe": "2021.1"}


def test_hype_only_company_scores_materially_lower_than_a_durable_one() -> None:
    durable = factor_severity(
        MIX, EXPOSURE, impact(["2024-01-15", "2024-04-15", "2024-07-15", "2024-10-15"])
    )
    hype = factor_severity(MIX, EXPOSURE, impact(["2025-07-01"] * 12))

    assert durable.value is not None and hype.value is not None
    assert hype.value < durable.value
    assert hype.value / durable.value < 0.8  # materially, not marginally


def test_capability_only_scores_below_equivalent_impact_evidence() -> None:
    same_quarters = ["2024-01-15", "2024-04-15", "2024-07-15", "2024-10-15"]
    impact_driven = factor_severity(MIX, EXPOSURE, impact(same_quarters))
    capability_driven = factor_severity(
        MIX, EXPOSURE, [{"filed": q, "keyword": "generative AI"} for q in same_quarters]
    )

    assert capability_driven.value is not None and impact_driven.value is not None
    assert capability_driven.value < impact_driven.value


def test_hype_damping_is_configurable() -> None:
    spike = impact(["2025-07-01"] * 4)

    undamped = factor_severity(MIX, EXPOSURE, spike, config={"hype_damping": 1.0})
    damped = factor_severity(MIX, EXPOSURE, spike, config={"hype_damping": 0.1})

    assert undamped.value is not None and damped.value is not None
    assert damped.value < undamped.value


def test_f_is_none_when_severity_cannot_be_measured() -> None:
    result = factor_severity([], EXPOSURE, impact(["2025-01-15"]))

    assert result.value is None
    assert result.status == "no_exposure_data"
    # The trend is still reported: the reviewer sees what was known, and what was not.
    assert result.inputs["impact_mentions"] == 1
