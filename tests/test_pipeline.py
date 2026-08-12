"""DVI-000 definition of done: the empty pipeline runs end-to-end on fixtures, offline."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from disruption_index.cli import main

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config"
FACTOR = "ai_screen_work"


def run(tmp_path: Path, *argv: str) -> int:
    return main(["--data-root", str(tmp_path), "--config-dir", str(REPO_CONFIG), *argv])


def test_pipeline_runs_end_to_end_offline(tmp_path: Path, capsys) -> None:
    assert run(tmp_path, "ingest", "--factor", FACTOR, "--source", "fixture") == 0
    assert run(tmp_path, "score", "--factor", FACTOR) == 0
    assert run(tmp_path, "publish", "--factor", FACTOR, "--as-of", "2026-01-01") == 0
    capsys.readouterr()

    processed = tmp_path / "processed" / FACTOR
    csv_path = processed / "index_2026-01-01.csv"
    header = csv.DictReader(csv_path.read_text(encoding="utf-8").splitlines()).fieldnames
    assert header and "V" in header and "observable" in header

    payload = json.loads((processed / "index_2026-01-01.json").read_text())
    assert payload["thesis"] and payload["falsified_if"]  # the thesis ships with the numbers
    assert payload["as_of"] == "2026-01-01"
    assert (processed / "index_2026-01-01.parquet").exists()

    # On fixture data alone nobody has fundamentals, so nobody has a falsifiable
    # observable, so nobody is published (DVI-014's hard gate). The withheld names are
    # named rather than quietly missing.
    assert payload["published"] == 0
    excluded = json.loads((processed / "excluded_2026-01-01.json").read_text())
    assert {row["reason"] for row in excluded["excluded"]} == {"no_falsifiable_observable"}


def test_stub_scores_are_null_not_invented(tmp_path: Path) -> None:
    run(tmp_path, "ingest", "--factor", FACTOR, "--source", "fixture")
    run(tmp_path, "score", "--factor", FACTOR)

    rows = [
        json.loads(line)
        for line in (tmp_path / "interim" / FACTOR / "scores.jsonl").read_text().splitlines()
        if line
    ]
    assert rows
    for row in rows:
        assert row["V"] is None
        assert set(row["pillars"].values()) == {None}
        assert row["status"].startswith("missing:")  # which pillars, by name
        assert set(row["pillar_status"]) == {"F", "R", "I", "X"}


def test_normalize_indexes_what_ingest_landed(tmp_path: Path) -> None:
    run(tmp_path, "ingest", "--factor", FACTOR, "--source", "fixture")
    run(tmp_path, "score", "--factor", FACTOR)

    lines = (tmp_path / "interim" / FACTOR / "raw_index.jsonl").read_text().splitlines()
    assert len(lines) == 3
    assert all(json.loads(line)["source"] == "fixture" for line in lines)


def test_backtest_refuses_with_one_snapshot(tmp_path: Path, capsys) -> None:
    run(tmp_path, "ingest", "--factor", FACTOR, "--source", "fixture")
    run(tmp_path, "score", "--factor", FACTOR)
    run(tmp_path, "publish", "--factor", FACTOR, "--as-of", "2026-01-01")
    capsys.readouterr()

    assert run(tmp_path, "backtest", "--factor", FACTOR) == 0
    assert "need >=2 dated snapshots" in capsys.readouterr().out


def test_snapshots_are_dated_not_overwritten(tmp_path: Path) -> None:
    run(tmp_path, "ingest", "--factor", FACTOR, "--source", "fixture")
    run(tmp_path, "score", "--factor", FACTOR)
    run(tmp_path, "publish", "--factor", FACTOR, "--as-of", "2026-01-01")
    run(tmp_path, "publish", "--factor", FACTOR, "--as-of", "2026-04-01")

    dated = [
        p for p in (tmp_path / "processed" / FACTOR).glob("index_*.json") if "latest" not in p.name
    ]
    assert len(dated) == 2
    # ...and one stable pointer at the newest, for the dashboard to read.
    latest = json.loads((tmp_path / "processed" / FACTOR / "index_latest.json").read_text())
    assert latest["as_of"] == "2026-04-01"


def test_unknown_factor_exits_with_config_error(tmp_path: Path, capsys) -> None:
    assert run(tmp_path, "score", "--factor", "no_such_factor") == 2
    assert "config error" in capsys.readouterr().err
