from __future__ import annotations

import pytest

from dvi.cli import main
from dvi.ingest import registry


def test_fixture_source_is_registered() -> None:
    assert "fixture" in registry.available()
    assert registry.create("fixture").source == "fixture"


def test_unknown_source_names_the_known_ones() -> None:
    with pytest.raises(KeyError, match="fixture"):
        registry.create("does-not-exist")


def test_ingest_then_rerun_is_idempotent(tmp_path, capsys) -> None:
    argv = ["--data-root", str(tmp_path), "ingest", "--source", "fixture"]

    assert main(argv) == 0
    assert "written=3" in capsys.readouterr().out

    assert main(argv) == 0
    assert "written=0" in capsys.readouterr().out

    assert (tmp_path / "raw" / "fixture" / "manifest.jsonl").exists()
    assert (tmp_path / "state" / "cursors" / "fixture.json").exists()


def test_reset_cursor_replays(tmp_path, capsys) -> None:
    argv = ["--data-root", str(tmp_path), "ingest", "--source", "fixture"]
    main(argv)
    capsys.readouterr()

    main([*argv, "--reset-cursor"])
    out = capsys.readouterr().out
    assert "written=0" in out and "deduped=3" in out
