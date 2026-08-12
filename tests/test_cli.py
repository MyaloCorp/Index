from __future__ import annotations

import json
from pathlib import Path

import pytest

from disruption_index.cli import main
from disruption_index.ingest import registry

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config"


def ingest_argv(tmp_path: Path, *extra: str) -> list[str]:
    return [
        "--data-root",
        str(tmp_path),
        "--config-dir",
        str(REPO_CONFIG),
        "ingest",
        "--factor",
        "ai_screen_work",
        "--source",
        "fixture",
        *extra,
    ]


def test_fixture_source_is_registered() -> None:
    assert "fixture" in registry.available()
    assert registry.create("fixture").source == "fixture"


def test_unknown_source_names_the_known_ones() -> None:
    with pytest.raises(KeyError, match="fixture"):
        registry.create("does-not-exist")


def test_ingest_then_rerun_is_idempotent(tmp_path: Path, capsys) -> None:
    assert main(ingest_argv(tmp_path)) == 0
    assert "written=3" in capsys.readouterr().out

    assert main(ingest_argv(tmp_path)) == 0
    assert "written=0" in capsys.readouterr().out

    assert (tmp_path / "raw" / "fixture" / "manifest.jsonl").exists()
    assert (tmp_path / "state" / "cursors" / "fixture.json").exists()


def test_reset_cursor_replays(tmp_path: Path, capsys) -> None:
    main(ingest_argv(tmp_path))
    capsys.readouterr()

    main(ingest_argv(tmp_path, "--reset-cursor"))
    out = capsys.readouterr().out
    assert "written=0" in out and "deduped=3" in out


def test_ingest_defaults_to_the_factors_configured_sources(tmp_path: Path, capsys) -> None:
    """Every source in the factor config runs; a source that cannot start is reported."""
    argv = ingest_argv(tmp_path)
    argv.remove("--source")
    argv.remove("fixture")

    # sec_companyfacts needs DVI_USER_AGENT, which CI deliberately does not set.
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert "fixture: written=3" in captured.out  # the offline source still ran
    assert "sec_companyfacts: FAILED" in captured.err
    assert "user_agent" in captured.err


def test_ingest_report_names_the_tickers_that_changed(tmp_path: Path, capsys) -> None:
    """A scheduled job needs to know what moved, not just that something did."""
    report = tmp_path / "ingest-report.json"

    main(ingest_argv(tmp_path, "--report", str(report)))
    capsys.readouterr()

    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["factor"] == "ai_screen_work"
    assert payload["sources"][0]["written"] == 3
    # The fixture source carries no ticker, so "touched" is honestly empty rather than
    # guessing which companies a record belongs to.
    assert payload["touched"] == []


def test_score_only_narrows_the_universe(tmp_path: Path, capsys) -> None:
    main(ingest_argv(tmp_path))
    capsys.readouterr()

    argv = [
        "--data-root",
        str(tmp_path),
        "--config-dir",
        str(REPO_CONFIG),
        "score",
        "--factor",
        "ai_screen_work",
        "--only",
        "ttec,task",
    ]
    assert main(argv) == 0
    assert "scored 2" in capsys.readouterr().out
