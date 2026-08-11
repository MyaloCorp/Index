"""Exporters (DVI-014): CSV, JSON, Parquet — one snapshot, three readers.

CSV for a human with a spreadsheet, JSON for a dashboard or API, Parquet for analysis over
the accumulated history. All three are written from the same built rows in one pass, so
they cannot disagree; the CSV and Parquet carry the flattened row, and the JSON carries
the nested evidence and provenance that do not fit a table.

Every file is stamped with the run date, because the *history* is the product: the backtest
(DVI-016) can only grade predictions that were frozen before the outcome was known.

Parquet needs `pyarrow`. If it is missing the other formats still land and the omission is
reported — a partial snapshot beats no snapshot, as long as nobody thinks it was complete.
"""

from __future__ import annotations

import csv
import json
import logging
from collections.abc import Sequence
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

from disruption_index.config import PILLARS, FactorConfig
from disruption_index.publish.index_builder import BuiltIndex, IndexRow

log = logging.getLogger(__name__)

CSV_COLUMNS = [
    "rank",
    "ticker",
    "name",
    "segment",
    "V",
    *PILLARS,
    *[f"{p}_contribution" for p in PILLARS],
    "observable",
    "fidelity",
    "status",
    "evidence_count",
    "top_evidence_accession",
    "top_evidence_url",
    "exposure_datasets",
    "filings",
]


def write_csv(path: Path, rows: Sequence[IndexRow]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: v for k, v in row.flat().items() if k in CSV_COLUMNS})
    return path


def write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def write_parquet(path: Path, rows: Sequence[IndexRow]) -> Path | None:
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:  # pragma: no cover - exercised only where pyarrow is absent
        log.warning("pyarrow not installed; skipping %s", path.name)
        return None

    flat = [row.flat() for row in rows]
    columns = {key: [row.get(key) for row in flat] for key in CSV_COLUMNS}
    pq.write_table(pa.table(columns), path)
    return path


def export_snapshot(
    factor: FactorConfig,
    index: BuiltIndex,
    out_dir: Path,
    as_of: date,
) -> dict[str, Path]:
    """Write the dated snapshot in every format. Returns format → path actually written."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = as_of.isoformat()
    written: dict[str, Path] = {}

    written["csv"] = write_csv(out_dir / f"index_{stamp}.csv", index.rows)

    payload = {
        "factor": factor.name,
        "as_of": stamp,
        # The thesis travels with the numbers: a ranking without it is a screen.
        "thesis": factor.thesis,
        "falsified_if": factor.falsified_if,
        "weights": factor.weights,
        "observables": list(factor.observables),
        "published": index.published,
        "withheld": len(index.excluded),
        "constituents": [asdict(row) for row in index.rows],
    }
    written["json"] = write_json(out_dir / f"index_{stamp}.json", payload)
    # A stable filename for anything that wants "the current index" without listing the
    # directory — the dashboard (DVI-018) reads this. The dated file is still the record.
    written["latest"] = write_json(out_dir / "index_latest.json", payload)

    parquet = write_parquet(out_dir / f"index_{stamp}.parquet", index.rows)
    if parquet is not None:
        written["parquet"] = parquet

    if index.excluded:
        written["excluded"] = write_json(
            out_dir / f"excluded_{stamp}.json",
            {"factor": factor.name, "as_of": stamp, "excluded": index.excluded},
        )
    return written
