"""DVI-014: ranked index, three formats, evidence, provenance, observable gate."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import pytest

from disruption_index.config import FactorConfig
from disruption_index.paths import DataLayout
from disruption_index.publish import run_publish
from disruption_index.publish.exporters import export_snapshot
from disruption_index.publish.index_builder import build_index, evidence_for, provenance_for

FACTOR = FactorConfig(
    name="ai_screen_work",
    thesis="Firms billing by the seat-hour lose pricing power.",
    falsified_if="Revenue per employee holds up for four quarters.",
    sources=(),
    weights={"I": 0.35, "F": 0.30, "R": 0.20, "X": 0.15},
    evidence={"published_snippets": 2},
    observables=("revenue_per_employee_decline", "headcount_reduction"),
)


def score(ticker: str, v: float | None, observable: str | None, rank: int | None = 1) -> dict:
    return {
        "ticker": ticker,
        "name": f"{ticker} Inc",
        "segment": "cxm_bpo",
        "core_task": "support interactions",
        "V": v,
        "rank": rank,
        "pillars": {"F": 0.9, "R": 0.8, "I": 0.9, "X": 0.6},
        "pillar_status": dict.fromkeys("FRIX", "ok"),
        "contributions": {"F": 0.27, "R": 0.16, "I": 0.315, "X": 0.09},
        "weights": FACTOR.weights,
        "normalization": "scale",
        "observable": observable,
        "fidelity": "industry",
        "status": "ok",
        "pillar_inputs": {
            "F": {
                "exposure_versions": {"aioe": "2021.1"},
                "mix_source": "bls_oes@2024:naics:561400",
            },
            "X": {"sources": {"debt_leverage": ["0001013880-25-000009"]}},
            "I": {"evidence_accessions": ["0001013880-25-000031"], "reviewer": "ms"},
        },
    }


EVIDENCE = [
    {
        "ticker": "TTEC",
        "accession": "0001013880-25-000031",
        "form": "10-Q",
        "filed": "2025-08-06",
        "section": "risk_factors",
        "url": "https://www.sec.gov/new.htm",
        "keyword": "automation",
        "snippet": "Clients are deflecting routine contacts to automated systems.",
    },
    {
        "ticker": "TTEC",
        "accession": "0001013880-24-000010",
        "form": "10-K",
        "filed": "2024-02-28",
        "section": "mdna",
        "url": "https://www.sec.gov/old.htm",
        "keyword": "pricing pressure",
        "snippet": "We experienced pricing pressure in renewals.",
    },
    {
        "ticker": "TTEC",
        "accession": "0001013880-23-000001",
        "form": "10-K",
        "filed": "2023-02-28",
        "section": "unknown",
        "url": "https://www.sec.gov/idx.htm",
        "keyword": "automation",
        "snippet": None,  # a bare hit: citable, but nothing quoted
    },
]


# ------------------------------------------------------------------ the hard gate


def test_a_company_without_an_observable_is_not_published() -> None:
    built = build_index(FACTOR, [score("TTEC", 71.0, None)], EVIDENCE)

    assert built.rows == []
    assert built.excluded[0]["reason"] == "no_falsifiable_observable"
    assert built.excluded[0]["ticker"] == "TTEC"


def test_an_observable_the_factor_never_declared_is_rejected() -> None:
    built = build_index(FACTOR, [score("TTEC", 71.0, "vibes_deteriorate")], EVIDENCE)

    assert built.rows == []
    assert built.excluded[0]["reason"] == "observable_not_declared_by_factor"


def test_a_company_with_an_observable_is_published_with_it() -> None:
    built = build_index(FACTOR, [score("TTEC", 71.0, "headcount_reduction")], EVIDENCE)

    assert built.published == 1
    assert built.rows[0].observable == "headcount_reduction"
    assert built.excluded == []


# ---------------------------------------------------------- evidence and provenance


def test_published_evidence_is_newest_first_and_carries_accession_and_url() -> None:
    rows = evidence_for(EVIDENCE, "TTEC", limit=2)

    assert [row["accession"] for row in rows] == [
        "0001013880-25-000031",
        "0001013880-24-000010",
    ]
    assert all(row["url"].startswith("https://www.sec.gov/") for row in rows)
    assert rows[0]["section"] == "risk_factors"


def test_quoted_passages_outrank_bare_hits() -> None:
    rows = evidence_for(EVIDENCE, "TTEC", limit=3)

    assert rows[-1]["snippet"] is None  # the reference sinks to the bottom, still cited


def test_every_score_traces_to_accessions_and_dataset_versions() -> None:
    provenance = provenance_for(score("TTEC", 71.0, "headcount_reduction"), EVIDENCE)

    assert provenance["exposure_versions"] == {"aioe": "2021.1"}
    assert "0001013880-25-000009" in provenance["accessions"]  # from the X pillar's filing
    assert "0001013880-25-000031" in provenance["accessions"]  # from the evidence corpus
    assert provenance["pillar_sources"]["I"]["reviewer"] == "ms"


# --------------------------------------------------------------------- exporters


def test_all_three_formats_are_written_and_agree(tmp_path: Path) -> None:
    built = build_index(
        FACTOR,
        [
            score("TTEC", 71.0, "headcount_reduction", rank=1),
            score("TASK", 42.0, "revenue_per_employee_decline", rank=2),
        ],
        EVIDENCE,
        evidence_per_company=2,
    )

    written = export_snapshot(FACTOR, built, tmp_path, date(2026, 1, 1))

    assert set(written) >= {"csv", "json", "parquet"}
    rows = list(csv.DictReader(written["csv"].read_text(encoding="utf-8").splitlines()))
    payload = json.loads(written["json"].read_text(encoding="utf-8"))
    import pyarrow.parquet as pq

    table = pq.read_table(written["parquet"]).to_pylist()

    assert [row["ticker"] for row in rows] == ["TTEC", "TASK"]  # ranked
    assert [c["ticker"] for c in payload["constituents"]] == ["TTEC", "TASK"]
    assert [row["ticker"] for row in table] == ["TTEC", "TASK"]
    assert float(rows[0]["V"]) == payload["constituents"][0]["V"] == table[0]["V"] == 71.0


def test_snapshots_are_date_stamped(tmp_path: Path) -> None:
    built = build_index(FACTOR, [score("TTEC", 71.0, "headcount_reduction")], EVIDENCE)

    export_snapshot(FACTOR, built, tmp_path, date(2026, 1, 1))
    export_snapshot(FACTOR, built, tmp_path, date(2026, 4, 1))

    assert {p.name for p in tmp_path.glob("index_*.csv")} == {
        "index_2026-01-01.csv",
        "index_2026-04-01.csv",
    }


def test_json_carries_the_thesis_evidence_and_pillar_breakdown(tmp_path: Path) -> None:
    built = build_index(
        FACTOR, [score("TTEC", 71.0, "headcount_reduction")], EVIDENCE, evidence_per_company=2
    )

    written = export_snapshot(FACTOR, built, tmp_path, date(2026, 1, 1))
    payload = json.loads(written["json"].read_text(encoding="utf-8"))
    company = payload["constituents"][0]

    assert payload["thesis"].startswith("Firms billing")
    assert payload["falsified_if"]
    assert set(company["pillars"]) == {"F", "R", "I", "X"}
    assert len(company["evidence"]) == 2
    assert company["evidence"][0]["url"]
    assert company["provenance"]["exposure_versions"] == {"aioe": "2021.1"}


def test_withheld_names_are_written_out_not_silently_dropped(tmp_path: Path) -> None:
    built = build_index(
        FACTOR,
        [score("TTEC", 71.0, "headcount_reduction"), score("QUIET", 60.0, None, rank=2)],
        EVIDENCE,
    )

    written = export_snapshot(FACTOR, built, tmp_path, date(2026, 1, 1))
    excluded = json.loads(written["excluded"].read_text(encoding="utf-8"))

    assert excluded["excluded"][0]["ticker"] == "QUIET"
    assert json.loads(written["json"].read_text())["withheld"] == 1


def test_run_publish_reads_the_scored_universe(tmp_path: Path) -> None:
    layout = DataLayout.at(tmp_path)
    interim = layout.interim / FACTOR.name
    interim.mkdir(parents=True)
    (interim / "scores.jsonl").write_text(
        json.dumps(score("TTEC", 71.0, "headcount_reduction")) + "\n", encoding="utf-8"
    )
    (interim / "evidence.jsonl").write_text(
        "\n".join(json.dumps(row) for row in EVIDENCE) + "\n", encoding="utf-8"
    )

    paths = run_publish(FACTOR, layout, date(2026, 1, 1))

    assert {p.suffix for p in paths} == {".csv", ".json", ".parquet"}
    assert all(p.exists() for p in paths)


def test_publishing_without_scores_says_so(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="dvi score"):
        run_publish(FACTOR, DataLayout.at(tmp_path), date(2026, 1, 1))
