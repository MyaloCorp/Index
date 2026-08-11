"""DVI-011: I is a human decision, logged, versioned, and evidence-backed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from disruption_index.config import Company, FactorConfig, Universe
from disruption_index.paths import DataLayout
from disruption_index.score import run_score
from disruption_index.score.pillars.inability import (
    candidate_score,
    inability,
    parse_reviews,
    review_queue,
)
from disruption_index.score.plugin import ScoreContext, create_factor

TRAPPED = [
    {
        "ticker": "TTEC",
        "accession": "0001013880-25-000031",
        "form": "10-Q",
        "filed": "2025-08-06",
        "section": "risk_factors",
        "url": "https://www.sec.gov/x.htm",
        "snippet": (
            "We bill clients per seat and per agent hour; headcount is our unit of delivery."
        ),
    }
]
RESELL_CAPABLE = [
    {
        "ticker": "SOFT",
        "accession": "0000000000-25-000001",
        "form": "10-K",
        "filed": "2025-02-01",
        "section": "business",
        "url": "https://www.sec.gov/y.htm",
        "snippet": (
            "Our AI capabilities are delivered as a software license and subscription, "
            "and we are moving customers to outcome-based pricing."
        ),
    }
]


def review(ticker: str, score: float, at: str, reviewer: str = "ms") -> dict[str, object]:
    return {
        "ticker": ticker,
        "score": score,
        "rationale": f"{ticker} bills by the seat; it cannot resell the automation.",
        "reviewer": reviewer,
        "reviewed_at": at,
        "evidence": ["0001013880-25-000031"],
    }


# ------------------------------------------------------------------- the proposal


def test_headcount_billed_incumbent_proposes_high() -> None:
    score, audit = candidate_score(TRAPPED)

    assert score == 1.0
    assert "per seat" in audit["trap_hits"]
    assert audit["resell_mentions"] == 0


def test_resell_capable_company_proposes_low() -> None:
    score, audit = candidate_score(RESELL_CAPABLE)

    assert score == 0.0
    assert audit["trap_mentions"] == 0
    assert "subscription" in audit["resell_hits"]


def test_mixed_language_lands_between() -> None:
    score, _ = candidate_score(TRAPPED + RESELL_CAPABLE)

    assert 0.0 < score < 1.0


def test_no_business_model_language_proposes_nothing() -> None:
    score, audit = candidate_score([{"snippet": "The weather was fine."}])

    assert score is None
    assert audit["snippets_read"] == 1


# --------------------------------------------------------------- the human decision


def test_an_unreviewed_company_gets_no_score() -> None:
    """A keyword count must never enter the index as a judgement."""
    result = inability("TTEC", TRAPPED, {})

    assert result.value is None
    assert result.status == "awaiting_human_review"
    assert result.inputs["candidate_score"] == 1.0  # the proposal is still published


def test_a_reviewed_company_carries_the_rationale_and_evidence() -> None:
    reviews = parse_reviews({"reviews": [review("TTEC", 0.9, "2026-01-15")]})

    result = inability("TTEC", TRAPPED, reviews)

    assert result.value == 0.9
    assert result.status == "human_reviewed"
    assert result.inputs["reviewer"] == "ms"
    assert result.inputs["rationale"].startswith("TTEC bills by the seat")
    assert result.inputs["evidence_accessions"] == ["0001013880-25-000031"]
    assert result.inputs["candidate_vs_review_delta"] == pytest.approx(-0.1)


def test_a_review_without_a_rationale_is_not_a_review() -> None:
    reviews = parse_reviews(
        {"reviews": [{"ticker": "TTEC", "score": 0.9, "reviewer": "", "reviewed_at": "2026-01-15"}]}
    )

    assert reviews == {}
    assert inability("TTEC", TRAPPED, reviews).status == "awaiting_human_review"


def test_overrides_are_versioned_diffs_not_silent_edits() -> None:
    reviews = parse_reviews(
        {
            "reviews": [
                review("TTEC", 0.9, "2026-01-15", reviewer="ms"),
                review("TTEC", 0.6, "2026-04-01", reviewer="jd"),
            ]
        }
    )

    result = inability("TTEC", TRAPPED, reviews)

    assert result.value == 0.6  # newest decision wins
    assert result.inputs["reviewer"] == "jd"
    assert result.inputs["review_revisions"] == 1
    assert result.inputs["superseded_reviews"][0]["score"] == 0.9  # the old call stays readable
    assert result.inputs["superseded_reviews"][0]["reviewer"] == "ms"


def test_resell_capable_company_in_an_exposed_industry_can_be_scored_low() -> None:
    """The trapped-incumbent principle: a beneficiary is not a short (CLAUDE.md #3)."""
    reviews = parse_reviews(
        {
            "reviews": [
                {
                    "ticker": "SOFT",
                    "score": 0.1,
                    "rationale": (
                        "Sells the automation as licensed software; adoption grows revenue."
                    ),
                    "reviewer": "ms",
                    "reviewed_at": "2026-02-01",
                }
            ]
        }
    )

    trapped = inability(
        "TTEC", TRAPPED, parse_reviews({"reviews": [review("TTEC", 0.95, "2026-02-01")]})
    )
    beneficiary = inability("SOFT", RESELL_CAPABLE, reviews)

    assert beneficiary.value < trapped.value
    assert beneficiary.value <= 0.2


# ----------------------------------------------------------------- the review queue


def test_queue_gives_the_reviewer_the_passages_behind_the_proposal() -> None:
    result = inability("TTEC", TRAPPED, {})

    item = review_queue("TTEC", TRAPPED, result)

    assert item["status"] == "awaiting_human_review"
    assert item["candidate_score"] == 1.0
    assert item["evidence"][0]["accession"] == "0001013880-25-000031"
    assert item["evidence"][0]["url"].startswith("https://www.sec.gov/")
    assert "per seat" in item["evidence"][0]["snippet"]


def test_scoring_writes_a_review_queue_for_humans(tmp_path: Path) -> None:
    layout = DataLayout.at(tmp_path / "data")
    interim = layout.interim / "ai_screen_work"
    interim.mkdir(parents=True)
    (interim / "evidence.jsonl").write_text(
        "\n".join(json.dumps(row) for row in TRAPPED) + "\n", encoding="utf-8"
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

    run_score(cfg, universe, layout, str(tmp_path / "config"))

    queue = json.loads((interim / "i_review_queue.json").read_text())
    assert queue[0]["ticker"] == "TTEC"
    assert queue[0]["status"] == "awaiting_human_review"


def test_plugin_reads_the_decision_log_from_config(tmp_path: Path) -> None:
    layout = DataLayout.at(tmp_path / "data")
    interim = layout.interim / "ai_screen_work"
    interim.mkdir(parents=True)
    (interim / "evidence.jsonl").write_text(
        "\n".join(json.dumps(row) for row in TRAPPED) + "\n", encoding="utf-8"
    )
    config_dir = tmp_path / "config"
    (config_dir / "reviews").mkdir(parents=True)
    (config_dir / "reviews" / "ai_screen_work_i.json").write_text(
        json.dumps({"reviews": [review("TTEC", 0.85, "2026-03-01")]}), encoding="utf-8"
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

    assert pillars["I"].value == 0.85
    assert pillars["I"].status == "human_reviewed"
