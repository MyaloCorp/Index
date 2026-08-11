"""DVI-015: validation gates publication; drift warns; every score traces to a source."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from disruption_index.config import FactorConfig
from disruption_index.paths import DataLayout
from disruption_index.publish import ValidationFailed, run_publish
from disruption_index.validate import run_validation
from disruption_index.validate.checks import (
    check_drift,
    check_freshness,
    check_provenance,
    check_ranges,
    check_schema,
)

FACTOR = FactorConfig(
    name="ai_screen_work",
    thesis="t",
    falsified_if="f",
    sources=(),
    weights={"I": 0.35, "F": 0.30, "R": 0.20, "X": 0.15},
    evidence={},
    observables=("headcount_reduction",),
)
AS_OF = date(2026, 1, 1)


def score(ticker: str = "TTEC", **overrides) -> dict:
    row = {
        "ticker": ticker,
        "name": f"{ticker} Inc",
        "segment": "cxm_bpo",
        "core_task": "support",
        "pillars": {"F": 0.9, "R": 0.8, "I": 0.9, "X": 0.6},
        "pillar_status": dict.fromkeys("FRIX", "ok"),
        "pillar_inputs": {
            "F": {"exposure_versions": {"aioe": "2021.1"}},
            "X": {"sources": {"debt_leverage": ["0001013880-25-000009"]}},
        },
        "weights": FACTOR.weights,
        "contributions": {"F": 0.27, "R": 0.16, "I": 0.315, "X": 0.09},
        "V": 83.5,
        "blend": 0.835,
        "rank": 1,
        "normalization": "scale",
        "status": "ok",
        "observable": "headcount_reduction",
        "fidelity": "industry",
    }
    row.update(overrides)
    return row


def published(**overrides) -> dict:
    row = {
        "ticker": "TTEC",
        "V": 83.5,
        "observable": "headcount_reduction",
        "provenance": {"accessions": ["0001013880-25-000009"], "exposure_versions": {"aioe": "1"}},
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------- schema


def test_missing_fields_are_errors() -> None:
    findings = check_schema([{"ticker": "TTEC"}])

    assert findings[0].severity == "error"
    assert "missing fields" in findings[0].message


def test_an_empty_score_table_is_an_error_not_a_pass() -> None:
    findings = check_schema([])

    assert findings[0].severity == "error"  # nothing to publish is a failure, not silence


def test_a_wrong_pillar_set_is_an_error() -> None:
    findings = check_schema([score(pillars={"F": 0.5, "R": 0.5})])

    assert findings[0].check == "schema"
    assert "expected" in findings[0].message


# ----------------------------------------------------------------------- range


def test_v_outside_0_100_is_an_error() -> None:
    findings = check_ranges([score(V=140.0)])

    assert any("outside 0-100" in f.message for f in findings)


def test_a_pillar_outside_0_1_is_an_error() -> None:
    findings = check_ranges([score(pillars={"F": 1.4, "R": 0.8, "I": 0.9, "X": 0.6})])

    assert any("outside 0-1" in f.message for f in findings)


def test_a_scored_row_with_a_null_pillar_is_an_error() -> None:
    """V should be impossible without four pillars; if it happens the compositor is broken."""
    findings = check_ranges([score(pillars={"F": None, "R": 0.8, "I": 0.9, "X": 0.6})])

    assert any("null pillar" in f.message for f in findings)


def test_clean_rows_produce_no_findings() -> None:
    assert check_ranges([score()]) == []
    assert check_schema([score()]) == []


# ------------------------------------------------------------------ freshness


def test_stale_fundamentals_block_the_run() -> None:
    findings = check_freshness(
        [{"ticker": "TTEC", "filed": "2024-01-01"}], [], as_of=AS_OF, max_fundamentals_age_days=200
    )

    assert findings[0].severity == "error"
    assert findings[0].subject == "TTEC"


def test_fresh_fundamentals_pass() -> None:
    assert check_freshness([{"ticker": "TTEC", "filed": "2025-11-01"}], [], as_of=AS_OF) == []


def test_stale_prices_warn_rather_than_block() -> None:
    findings = check_freshness([], [{"ticker": "TTEC", "date": "2025-11-01"}], as_of=AS_OF)

    assert findings[0].severity == "warn"


# ----------------------------------------------------------------- provenance


def test_a_score_with_no_source_cannot_be_published() -> None:
    findings = check_provenance([published(provenance={})])

    assert findings[0].severity == "error"
    assert "no accession or dataset version" in findings[0].message


def test_a_published_row_without_an_observable_is_an_error() -> None:
    findings = check_provenance([published(observable=None)])

    assert any("no observable" in f.message for f in findings)


def test_a_fully_sourced_row_passes() -> None:
    assert check_provenance([published()]) == []


# ---------------------------------------------------------------------- drift


def test_a_large_pillar_move_is_flagged_but_never_blocks() -> None:
    previous = [score(pillars={"F": 0.2, "R": 0.8, "I": 0.9, "X": 0.6})]

    findings = check_drift([score()], previous, threshold=0.25)

    assert findings[0].severity == "warn"  # a thesis playing out fast looks like a bug
    assert "F moved" in findings[0].message
    assert findings[0].detail["previous"] == 0.2


def test_a_small_move_is_not_flagged() -> None:
    previous = [score(pillars={"F": 0.85, "R": 0.8, "I": 0.9, "X": 0.6})]

    assert check_drift([score()], previous, threshold=0.25) == []


def test_a_pillar_appearing_or_vanishing_is_flagged() -> None:
    previous = [score(pillars={"F": None, "R": 0.8, "I": 0.9, "X": 0.6})]

    findings = check_drift([score()], previous)

    assert findings[0].message == "F appeared"


def test_a_new_company_is_flagged_for_review() -> None:
    findings = check_drift([score("NEWCO")], [score("TTEC")])

    assert findings[0].message == "new to the index"


# ------------------------------------------------------------- the gate itself


def _seed(tmp_path: Path, rows: list[dict]) -> DataLayout:
    layout = DataLayout.at(tmp_path)
    interim = layout.interim / FACTOR.name
    interim.mkdir(parents=True)
    (interim / "scores.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
    )
    return layout


def test_validation_writes_a_dated_report(tmp_path: Path) -> None:
    layout = _seed(tmp_path, [score()])

    report = run_validation(FACTOR, layout, as_of=AS_OF)

    assert report.ok
    payload = json.loads(
        (layout.processed / FACTOR.name / "validation_2026-01-01.json").read_text()
    )
    assert payload["ok"] is True and payload["errors"] == 0


def test_a_failed_check_refuses_to_publish_and_leaves_the_last_index_intact(
    tmp_path: Path,
) -> None:
    layout = _seed(tmp_path, [score()])
    run_publish(FACTOR, layout, date(2025, 10, 1))
    good = (layout.processed / FACTOR.name / "index_2025-10-01.json").read_bytes()

    # Now corrupt the scores the way a broken upstream would.
    (layout.interim / FACTOR.name / "scores.jsonl").write_text(
        json.dumps(score(V=999.0)) + "\n", encoding="utf-8"
    )

    with pytest.raises(ValidationFailed, match="validation failed"):
        run_publish(FACTOR, layout, date(2026, 1, 1))

    assert not (layout.processed / FACTOR.name / "index_2026-01-01.json").exists()
    assert (layout.processed / FACTOR.name / "index_2025-10-01.json").read_bytes() == good


def test_publishing_can_be_forced_past_the_gate_for_debugging(tmp_path: Path) -> None:
    layout = _seed(tmp_path, [score(V=999.0)])

    paths = run_publish(FACTOR, layout, AS_OF, validate=False)

    assert any(p.suffix == ".csv" for p in paths)


def test_drift_against_the_previous_snapshot_is_reported_not_fatal(tmp_path: Path) -> None:
    layout = _seed(tmp_path, [score()])
    run_publish(FACTOR, layout, date(2025, 10, 1))
    (layout.interim / FACTOR.name / "scores.jsonl").write_text(
        json.dumps(score(pillars={"F": 0.1, "R": 0.8, "I": 0.9, "X": 0.6})) + "\n",
        encoding="utf-8",
    )

    report = run_validation(FACTOR, layout, as_of=AS_OF)

    assert report.ok  # drift alone never blocks
    assert any(f.check == "drift" and "F moved" in f.message for f in report.warnings)
