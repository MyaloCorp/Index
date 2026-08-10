from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from disruption_index.config import ConfigError, load_factor, load_universe

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config"


def write_factor(tmp_path: Path, **overrides) -> Path:
    data = yaml.safe_load(
        (REPO_CONFIG / "factors" / "ai_screen_work.yaml").read_text(encoding="utf-8")
    )
    data.update(overrides)
    (tmp_path / "factors").mkdir(parents=True, exist_ok=True)
    (tmp_path / "factors" / "f.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return tmp_path


def test_shipped_configs_load() -> None:
    universe = load_universe(REPO_CONFIG)
    factor = load_factor("ai_screen_work", REPO_CONFIG)

    assert "TTEC" in universe.tickers()
    assert factor.name == "ai_screen_work"
    assert set(factor.weights) == {"F", "R", "I", "X"}
    assert factor.evidence["keywords"]  # DVI-003 reads its query surface from config
    assert factor.observables


def test_every_universe_member_names_the_task_at_risk() -> None:
    for company in load_universe(REPO_CONFIG).companies:
        assert company.core_task, f"{company.ticker} has no core_task"


def test_universe_member_without_core_task_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "universe.yaml").write_text(
        yaml.safe_dump({"companies": [{"ticker": "X", "name": "X Corp"}]}), encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="core_task"):
        load_universe(tmp_path)


def test_weights_must_sum_to_one(tmp_path: Path) -> None:
    cfg = write_factor(tmp_path, pillars={"weights": {"F": 0.5, "R": 0.5, "I": 0.5, "X": 0.5}})
    with pytest.raises(ConfigError, match="sum to"):
        load_factor("f", cfg)


def test_factor_without_thesis_is_rejected(tmp_path: Path) -> None:
    cfg = write_factor(tmp_path, thesis="  ")
    with pytest.raises(ConfigError, match="thesis"):
        load_factor("f", cfg)


def test_factor_without_falsification_condition_is_rejected(tmp_path: Path) -> None:
    cfg = write_factor(tmp_path, falsified_if="")
    with pytest.raises(ConfigError, match="falsified_if"):
        load_factor("f", cfg)


def test_missing_config_file_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="missing config file"):
        load_factor("nope", tmp_path)
