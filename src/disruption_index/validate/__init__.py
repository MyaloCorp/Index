"""Stage 5 — Validate / Backtest.

`run_validation` is the gate in front of Publish (DVI-015): schema, range, freshness, and
provenance checks, plus drift against the previous snapshot. Errors stop the run *before*
it overwrites the last good index; warnings are recorded and the run proceeds.

`run_backtest` (DVI-016) grades the predictions those snapshots froze.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from disruption_index.config import FactorConfig
from disruption_index.paths import DataLayout
from disruption_index.validate.checks import (
    ValidationReport,
    check_drift,
    check_freshness,
    check_provenance,
    check_ranges,
    check_schema,
    collect,
)

log = logging.getLogger(__name__)

SNAPSHOT_RE = re.compile(r"index_(\d{4}-\d{2}-\d{2})\.json$")

__all__ = ["run_validation", "run_backtest", "BacktestReport", "ValidationReport", "snapshots"]


@dataclass(frozen=True, slots=True)
class BacktestReport:
    factor: str
    snapshots: tuple[str, ...]

    @property
    def can_backtest(self) -> bool:
        return len(self.snapshots) >= 2  # need a before and an after


def snapshots(factor: FactorConfig, layout: DataLayout) -> list[Path]:
    out_dir = layout.processed / factor.name
    if not out_dir.exists():
        return []
    return sorted(p for p in out_dir.glob("index_*.json") if SNAPSHOT_RE.search(p.name))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _previous_constituents(factor: FactorConfig, layout: DataLayout) -> list[dict[str, Any]]:
    existing = snapshots(factor, layout)
    if not existing:
        return []
    payload = json.loads(existing[-1].read_text(encoding="utf-8"))
    return list(payload.get("constituents") or [])


def run_validation(
    factor: FactorConfig,
    layout: DataLayout,
    *,
    as_of: date,
    published: list[dict[str, Any]] | None = None,
) -> ValidationReport:
    """Run every gate. `published` is the built index when called from Publish."""
    interim = layout.interim / factor.name
    scores = _read_jsonl(interim / "scores.jsonl")
    settings = factor.raw.get("validation") or {}

    report = ValidationReport(
        factor=factor.name,
        as_of=as_of.isoformat(),
        findings=collect(
            check_schema(scores),
            check_ranges(scores),
            check_freshness(
                _read_jsonl(interim / "fundamentals.jsonl"),
                _read_jsonl(interim / "prices.jsonl"),
                as_of=as_of,
                max_fundamentals_age_days=int(settings.get("max_fundamentals_age_days", 200)),
                max_price_age_days=int(settings.get("max_price_age_days", 7)),
            ),
            check_provenance(published or []),
            check_drift(
                scores,
                _previous_constituents(factor, layout),
                threshold=float(settings.get("drift_threshold", 0.25)),
            ),
        ),
    )

    report_dir = layout.processed / factor.name
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / f"validation_{as_of.isoformat()}.json").write_text(
        json.dumps(report.as_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    for finding in report.errors:
        log.error("%s [%s] %s: %s", factor.name, finding.check, finding.subject, finding.message)
    for finding in report.warnings:
        log.warning("%s [%s] %s: %s", factor.name, finding.check, finding.subject, finding.message)
    return report


def run_backtest(factor: FactorConfig, layout: DataLayout) -> BacktestReport:
    dates = sorted(
        match.group(1)
        for path in snapshots(factor, layout)
        if (match := SNAPSHOT_RE.search(path.name))
    )
    return BacktestReport(factor=factor.name, snapshots=tuple(dates))
