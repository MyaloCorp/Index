"""Stage 5 — Validate / Backtest.

Data validation is DVI-015 and thesis-tracking is DVI-016. Today this reports which dated
snapshots exist, because that inventory is the precondition for both: you cannot backtest
predictions you never froze.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from disruption_index.config import FactorConfig
from disruption_index.paths import DataLayout

SNAPSHOT_RE = re.compile(r"index_(\d{4}-\d{2}-\d{2})\.json$")


@dataclass(frozen=True, slots=True)
class BacktestReport:
    factor: str
    snapshots: tuple[str, ...]

    @property
    def can_backtest(self) -> bool:
        return len(self.snapshots) >= 2  # need a before and an after


def run_backtest(factor: FactorConfig, layout: DataLayout) -> BacktestReport:
    out_dir = layout.processed / factor.name
    dates = sorted(
        m.group(1)
        for p in (out_dir.glob("index_*.json") if out_dir.exists() else [])
        if (m := SNAPSHOT_RE.search(Path(p).name))
    )
    return BacktestReport(factor=factor.name, snapshots=tuple(dates))
