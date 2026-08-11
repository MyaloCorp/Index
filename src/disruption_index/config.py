"""Config spine — the universe and the per-factor definition (§7.1).

Both are data, not code. A factor is a YAML file; adding one is stages 2-5 reused
unchanged (§11). Loading validates the parts the pipeline relies on, so a typo fails at
the CLI boundary rather than three stages later inside a scoring loop.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_DIR = Path("config")
PILLARS = ("F", "R", "I", "X")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Company:
    ticker: str
    name: str
    segment: str = ""
    core_task: str = ""
    cik: str | None = None
    naics: str | None = None
    """Operator-verified industry code. Beats any table lookup in the crosswalk (DVI-007)."""


@dataclass(frozen=True, slots=True)
class Universe:
    companies: tuple[Company, ...]
    filters: dict[str, Any] = field(default_factory=dict)

    def tickers(self) -> list[str]:
        return [c.ticker for c in self.companies]


@dataclass(frozen=True, slots=True)
class FactorConfig:
    name: str
    thesis: str
    falsified_if: str
    sources: tuple[str, ...]
    weights: dict[str, float]
    evidence: dict[str, Any]
    observables: tuple[str, ...]
    exposure: dict[str, Any] = field(default_factory=dict)
    pillars: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"missing config file: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a YAML mapping")
    return data


def load_universe(config_dir: Path | str = DEFAULT_CONFIG_DIR) -> Universe:
    data = _read_yaml(Path(config_dir) / "universe.yaml")
    rows = data.get("companies") or []
    if not rows:
        raise ConfigError("universe.yaml lists no companies")
    companies = []
    for row in rows:
        if not row.get("ticker") or not row.get("name"):
            raise ConfigError(f"universe entry needs ticker and name: {row!r}")
        if not row.get("core_task"):
            # Thesis-first: a member with no named automatable task is a screen result,
            # not a claim. Refuse it at load time (CLAUDE.md #1).
            raise ConfigError(f"{row['ticker']}: core_task is required — name the task at risk")
        companies.append(
            Company(
                ticker=str(row["ticker"]).upper(),
                name=row["name"],
                segment=row.get("segment", ""),
                core_task=row["core_task"],
                cik=str(row["cik"]).zfill(10) if row.get("cik") else None,
                naics=str(row["naics"]).strip() if row.get("naics") else None,
            )
        )
    return Universe(companies=tuple(companies), filters=data.get("filters") or {})


def load_factor(name: str, config_dir: Path | str = DEFAULT_CONFIG_DIR) -> FactorConfig:
    data = _read_yaml(Path(config_dir) / "factors" / f"{name}.yaml")

    for required in ("thesis", "falsified_if"):
        if not str(data.get(required, "")).strip():
            raise ConfigError(f"{name}: `{required}` is required — the thesis defines the factor")

    weights = dict((data.get("pillars") or {}).get("weights") or {})
    missing = [p for p in PILLARS if p not in weights]
    if missing:
        raise ConfigError(f"{name}: missing pillar weights {missing}")
    total = sum(weights.values())
    if abs(total - 1.0) > 1e-6:
        raise ConfigError(f"{name}: pillar weights sum to {total}, expected 1.0")

    observables = tuple(data.get("observables") or ())
    if not observables:
        raise ConfigError(f"{name}: at least one falsifiable observable is required")

    return FactorConfig(
        name=data.get("factor", name),
        thesis=data["thesis"].strip(),
        falsified_if=data["falsified_if"].strip(),
        sources=tuple(data.get("sources") or ()),
        weights={p: float(weights[p]) for p in PILLARS},
        evidence=data.get("evidence") or {},
        observables=observables,
        exposure=data.get("exposure") or {},
        pillars=data.get("pillars") or {},
        raw=data,
    )
