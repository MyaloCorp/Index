"""DVI-018: the dashboard is static, reads the published JSON, and hides nothing."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from disruption_index.config import FactorConfig
from disruption_index.paths import DataLayout
from disruption_index.publish import run_publish

SITE = Path(__file__).resolve().parents[1] / "site" / "index.html"
HTML = SITE.read_text(encoding="utf-8")

FACTOR = FactorConfig(
    name="ai_screen_work",
    thesis="Firms billing by the seat-hour lose pricing power.",
    falsified_if="Revenue per employee holds up.",
    sources=(),
    weights={"I": 0.35, "F": 0.30, "R": 0.20, "X": 0.15},
    evidence={},
    observables=("headcount_reduction",),
)


def test_the_page_is_fully_static_with_no_backend() -> None:
    """Deployable to Pages means: nothing it needs can live on a server."""
    remote = re.findall(r'(?:src|href)="(https?://[^"]+)"', HTML)
    assert remote == []
    assert "index_latest.json" in HTML  # it reads a file, not an API


def test_the_page_renders_every_required_view() -> None:
    for needle in ("Thesis", "Falsified if", "Pillar breakdown", "Evidence", "observable"):
        assert needle in HTML
    for pillar in ("F", "R", "I", "X"):
        assert f'{pillar}: "' in HTML or f'"{pillar}"' in HTML


def test_the_page_states_an_empty_index_rather_than_faking_rows() -> None:
    assert "Nothing published in this snapshot" in HTML
    assert "publication gate working" in HTML


def test_untrusted_filing_text_is_escaped_before_rendering() -> None:
    """Snippets are third-party text pulled from filings; they are never injected raw."""
    assert "function escapeHtml" in HTML
    assert "escapeHtml(e.snippet)" in HTML


def test_publish_writes_the_file_the_dashboard_reads(tmp_path: Path) -> None:
    layout = DataLayout.at(tmp_path)
    interim = layout.interim / FACTOR.name
    interim.mkdir(parents=True)
    (interim / "scores.jsonl").write_text(
        json.dumps(
            {
                "ticker": "TTEC",
                "name": "TTEC Holdings",
                "segment": "cxm_bpo",
                "core_task": "support interactions",
                "V": 71.0,
                "rank": 1,
                "pillars": {"F": 0.9, "R": 0.8, "I": 0.9, "X": 0.6},
                "pillar_status": dict.fromkeys("FRIX", "ok"),
                "pillar_inputs": {"F": {"exposure_versions": {"aioe": "2021.1"}}},
                "contributions": {"F": 0.27, "R": 0.16, "I": 0.315, "X": 0.09},
                "weights": FACTOR.weights,
                "normalization": "scale",
                "status": "ok",
                "observable": "headcount_reduction",
                "fidelity": "industry",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    run_publish(FACTOR, layout, date(2026, 1, 1))

    latest = json.loads((layout.processed / FACTOR.name / "index_latest.json").read_text())
    assert latest["as_of"] == "2026-01-01"
    company = latest["constituents"][0]
    # Exactly the fields the page reads.
    assert {"rank", "ticker", "name", "segment", "V", "pillars", "observable", "evidence"} <= set(
        company
    )
    assert latest["thesis"] and latest["weights"]


def test_an_older_snapshot_can_still_be_viewed(tmp_path: Path) -> None:
    """?data=index_<date>.json — what the index predicted then, not what it says now."""
    assert 'params.get("data")' in HTML
