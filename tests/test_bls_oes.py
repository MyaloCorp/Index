"""DVI-005: BLS OES industry-occupation matrix."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from disruption_index.config import FactorConfig
from disruption_index.ingest import run_ingest
from disruption_index.ingest.bls_oes import BlsOesAdapter, release_from
from disruption_index.ingest.dataset import DatasetConfigError
from disruption_index.normalize.industry_mix import parse as parse_mix
from disruption_index.normalize.industry_mix import run_industry_mix

FIXTURES = Path(__file__).parent / "fixtures" / "datasets"
OES_CSV = (FIXTURES / "oes_sample.csv").read_bytes()


def factor(exposure: dict) -> FactorConfig:
    return FactorConfig(
        name="ai_screen_work",
        thesis="t",
        falsified_if="f",
        sources=("bls_oes",),
        weights={"F": 0.25, "R": 0.3, "I": 0.3, "X": 0.15},
        evidence={},
        observables=("headcount_reduction",),
        exposure=exposure,
    )


# --------------------------------------------------------------------------- DVI-005


def test_industry_weights_sum_to_one_over_reported_employment() -> None:
    weights, _ = parse_mix(OES_CSV, version="2024")

    support = [w for w in weights if w.industry_code == "561400"]
    assert round(sum(w.weight for w in support), 6) == 1.0
    csr = next(w for w in support if w.occupation_code == "43-4051")
    assert csr.weight == 0.625  # 250k of the 400k reported, not of the 500k total
    assert csr.version == "2024"


def test_all_occupations_row_is_not_double_counted() -> None:
    weights, coverage = parse_mix(OES_CSV, version="2024")

    assert all(w.occupation_code != "00-0000" for w in weights)
    support = next(c for c in coverage if c.industry_code == "561400")
    assert support.total_employment_row == 500_000
    assert support.reported_employment == 400_000


def test_suppressed_cells_are_reported_not_dropped_silently() -> None:
    _, coverage = parse_mix(OES_CSV, version="2024")

    by_industry = {c.industry_code: c for c in coverage}
    assert by_industry["561400"].occupations_suppressed == 1
    assert by_industry["561300"].occupations_suppressed == 1
    # Weights describe the employment we can see, and the gap is quantified.
    assert by_industry["561400"].reported_share == 0.8


def test_run_industry_mix_writes_weights_and_coverage(
    layout, store_factory, cursors, frozen_now
) -> None:
    local = layout.root / "oes.csv"
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes(OES_CSV)
    cfg = factor({"industry_matrix": {"version": "2024", "path": str(local)}})
    run_ingest(
        BlsOesAdapter([release_from(cfg)]), store_factory("bls_oes"), cursors, now=frozen_now
    )

    weights_path, coverage_path = run_industry_mix(cfg, layout)

    rows = [json.loads(line) for line in weights_path.read_text().splitlines() if line]
    assert {r["industry_code"] for r in rows} == {"561400", "561300"}
    coverage = json.loads(coverage_path.read_text())
    assert all(c["version"] == "2024" for c in coverage)
    assert any(c["occupations_suppressed"] for c in coverage)


def test_missing_industry_matrix_config_is_a_clear_error() -> None:
    with pytest.raises(DatasetConfigError, match="industry_matrix"):
        release_from(factor({}))
