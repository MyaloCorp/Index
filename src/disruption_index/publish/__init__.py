"""Stage 4 — Publish.

Writes a dated snapshot in CSV, JSON, and Parquet. Dated, not overwritten: the index is a
set of falsifiable predictions, and the backtest (DVI-016) can only grade predictions that
were frozen before the outcome was known — so the accumulated history *is* the product.
"""

from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path
from typing import Any

from disruption_index.config import FactorConfig
from disruption_index.paths import DataLayout
from disruption_index.publish.exporters import export_snapshot
from disruption_index.publish.index_builder import BuiltIndex, build_index

log = logging.getLogger(__name__)

__all__ = ["run_publish", "build_index", "export_snapshot", "BuiltIndex"]


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def run_publish(factor: FactorConfig, layout: DataLayout, as_of: date) -> list[Path]:
    interim = layout.interim / factor.name
    scores_path = interim / "scores.jsonl"
    if not scores_path.exists():
        raise FileNotFoundError(
            f"no scores to publish; run `dvi score --factor {factor.name}` first"
        )

    index = build_index(
        factor,
        _read_jsonl(scores_path),
        _read_jsonl(interim / "evidence.jsonl"),
        evidence_per_company=int(factor.evidence.get("published_snippets") or 3),
    )
    written = export_snapshot(factor, index, layout.processed / factor.name, as_of)

    log.info(
        "%s: published %d, withheld %d, formats %s",
        factor.name,
        index.published,
        len(index.excluded),
        ", ".join(sorted(written)),
    )
    return [written[key] for key in sorted(written)]
