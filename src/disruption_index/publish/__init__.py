"""Stage 4 — Publish.

Writes a dated snapshot. Dated, not overwritten: the index is a set of falsifiable
predictions, and the backtest (DVI-016) can only score predictions that were frozen
before the outcome was known. Full exporters + evidence bundles are DVI-014.
"""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

from disruption_index.config import PILLARS, FactorConfig
from disruption_index.paths import DataLayout

COLUMNS = ["rank", "ticker", "name", "segment", "V", *PILLARS, "observable", "fidelity", "status"]


def run_publish(factor: FactorConfig, layout: DataLayout, as_of: date) -> list[Path]:
    scores_path = layout.interim / factor.name / "scores.jsonl"
    if not scores_path.exists():
        raise FileNotFoundError(
            f"no scores to publish; run `dvi score --factor {factor.name}` first"
        )

    rows = [
        json.loads(line) for line in scores_path.read_text(encoding="utf-8").splitlines() if line
    ]
    # Ranked output: most vulnerable first, unscored names last but still present.
    rows.sort(key=lambda r: (r.get("rank") is None, r.get("rank") or 0, r["ticker"]))
    out_dir = layout.processed / factor.name
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = as_of.isoformat()

    csv_path = out_dir / f"index_{stamp}.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "rank": row.get("rank"),
                    "ticker": row["ticker"],
                    "name": row["name"],
                    "segment": row.get("segment", ""),
                    "V": row.get("V"),
                    **{p: (row.get("pillars") or {}).get(p) for p in PILLARS},
                    "observable": row.get("observable"),
                    "fidelity": row.get("fidelity"),
                    "status": row.get("status"),
                }
            )

    json_path = out_dir / f"index_{stamp}.json"
    json_path.write_text(
        json.dumps(
            {
                "factor": factor.name,
                "as_of": stamp,
                # The thesis travels with the numbers — a ranking without it is a screen.
                "thesis": factor.thesis,
                "falsified_if": factor.falsified_if,
                "weights": factor.weights,
                "observables": list(factor.observables),
                "constituents": rows,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return [csv_path, json_path]
