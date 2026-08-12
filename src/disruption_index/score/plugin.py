"""Factor plugin contract (DVI-008) — the factor-pluggable seam (§1, §3.3, §11).

A factor is three things: a config file, an exposure source, and a plugin that turns
resolved company data into pillar values. Everything else — normalization, weighting,
compositing, publishing, backtesting — is shared and factor-agnostic. Adding a second
factor must never require editing the engine; if it does, the seam is in the wrong place.

Two rules the engine enforces on every plugin:

* **A pillar is a number with a reason, or it is `None` with a status.** There is no third
  option. A plugin that cannot compute `R` says so; it does not return 0.5.
* **A composite needs every pillar.** `V` is only produced when all four are present, so a
  company with two missing pillars can never out-rank one with four measured ones.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from disruption_index.config import PILLARS, Company, FactorConfig, Universe
from disruption_index.paths import DataLayout


@dataclass(frozen=True, slots=True)
class PillarResult:
    """One pillar for one company."""

    value: float | None
    status: str
    """`ok`, or why not: `pending_implementation`, `no_exposure_data`, `no_segment_disclosure`…"""
    inputs: dict[str, Any] = field(default_factory=dict)
    """What went in, for audit — the numbers a reviewer would need to check the value."""
    notes: str = ""

    @property
    def ok(self) -> bool:
        return self.value is not None and self.status == "ok"


class ScoreContext:
    """Everything Normalize produced, loaded once and shared across companies.

    Plugins read tables through here rather than touching `data/` themselves, so a new
    factor cannot accidentally depend on a file layout that later moves.
    """

    def __init__(
        self,
        factor: FactorConfig,
        universe: Universe,
        layout: DataLayout,
        config_dir: Path | str = "config",
    ) -> None:
        self.factor = factor
        self.universe = universe
        self.layout = layout
        self.config_dir = Path(config_dir)
        self.interim = layout.interim / factor.name
        self._cache: dict[str, list[dict[str, Any]]] = {}
        self._segments: dict[str, Any] | None = None
        self._reviews: Any | None = None
        self._disclosure: dict[str, Any] | None = None

    def table(self, name: str) -> list[dict[str, Any]]:
        """A normalized JSONL table by name, e.g. `entities`, `exposure`, `fundamentals`."""
        if name not in self._cache:
            path: Path = self.interim / f"{name}.jsonl"
            self._cache[name] = (
                [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
                if path.exists()
                else []
            )
        return self._cache[name]

    def rows_for(self, name: str, ticker: str, key: str = "ticker") -> list[dict[str, Any]]:
        return [row for row in self.table(name) if row.get(key) == ticker]

    def segments_for(self, ticker: str) -> list[dict[str, Any]]:
        """Reviewed segment disclosure, if an operator has mapped it.

        XBRL company-facts is dimensionless (DVI-002), so segment revenue cannot be
        derived automatically. It arrives as a reviewed file keyed by ticker, or not at
        all — and "not at all" simply means R falls back to a coarser tier.
        """
        if self._segments is None:
            path = Path(self.config_dir) / "segments" / f"{self.factor.name}.json"
            payload = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            self._segments = payload if isinstance(payload, dict) else {}
        rows = self._segments.get(ticker) or []
        return list(rows) if isinstance(rows, list) else []

    def disclosure_for(self, ticker: str) -> dict[str, Any]:
        """Reviewed non-XBRL disclosure (customer concentration, contract duration).

        These are read out of filings by a human because no XBRL concept carries them.
        Absent means unknown — never a comfortable default.
        """
        if self._disclosure is None:
            path = Path(self.config_dir) / "disclosure" / f"{self.factor.name}.json"
            payload = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            self._disclosure = payload if isinstance(payload, dict) else {}
        row = self._disclosure.get(ticker) or {}
        return dict(row) if isinstance(row, dict) else {}

    def reviews(self) -> Any:
        """The human-review decision log for this factor (DVI-011), if one exists."""
        if self._reviews is None:
            path = Path(self.config_dir) / "reviews" / f"{self.factor.name}_i.json"
            self._reviews = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return self._reviews


class FactorPlugin(ABC):
    """Factor-specific logic. The compositing engine below never subclasses this."""

    name: str

    @abstractmethod
    def pillars(self, company: Company, ctx: ScoreContext) -> Mapping[str, PillarResult]:
        """Return one `PillarResult` per pillar in `PILLARS` for this company."""

    def observable(self, company: Company, ctx: ScoreContext) -> str | None:
        """The falsifiable observable this company is admitted on (CLAUDE.md #2)."""
        return None


_FACTORS: dict[str, Callable[[FactorConfig], FactorPlugin]] = {}


def register_factor(
    name: str,
) -> Callable[[Callable[[FactorConfig], FactorPlugin]], Callable[[FactorConfig], FactorPlugin]]:
    def decorate(
        factory: Callable[[FactorConfig], FactorPlugin],
    ) -> Callable[[FactorConfig], FactorPlugin]:
        if name in _FACTORS:
            raise KeyError(f"factor plugin already registered: {name}")
        _FACTORS[name] = factory
        return factory

    return decorate


def create_factor(config: FactorConfig) -> FactorPlugin:
    plugin = config.raw.get("plugin") or config.name
    try:
        factory = _FACTORS[str(plugin)]
    except KeyError:
        known = ", ".join(available_factors()) or "(none)"
        raise KeyError(f"no factor plugin {plugin!r}; registered: {known}") from None
    return factory(config)


def available_factors() -> list[str]:
    return sorted(_FACTORS)


# ------------------------------------------------------------------ compositing engine


def composite(
    pillars: Mapping[str, PillarResult], weights: Mapping[str, float]
) -> tuple[float | None, str]:
    """Weighted blend of the four pillars, or `(None, why-not)`.

    Deliberately all-or-nothing. Re-weighting the pillars that happen to exist would let a
    company with only `X` measured score as if the whole thesis had been checked.
    """
    missing = [p for p in PILLARS if not pillars.get(p, PillarResult(None, "absent")).ok]
    if missing:
        return None, "missing:" + ",".join(sorted(missing))
    total = sum(weights[p] * float(pillars[p].value or 0.0) for p in PILLARS)
    return round(total, 8), "ok"


def rank_percentile(values: Iterable[float | None]) -> list[float | None]:
    """Cross-sectional rank in 0-1, `None` preserved.

    Used where a factor config asks for `rank_percentile` normalization: pillars measured
    in different units (a margin, a share, a leverage ratio) are only comparable by rank.
    """
    items = list(values)
    present = sorted(v for v in items if v is not None)
    if not present:
        return [None] * len(items)
    denominator = max(len(present) - 1, 1)
    ranks = {value: index / denominator for index, value in enumerate(present)}
    return [None if v is None else round(ranks[v], 6) for v in items]
