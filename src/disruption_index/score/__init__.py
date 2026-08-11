"""Stage 3 — Score.

The pillars themselves land in DVI-008..013. This stage exists now so the pipeline runs
end-to-end, and it deliberately emits `null` pillars with a `pending` status rather than
placeholder numbers: a fabricated 0.5 would propagate into the published index and read
as a finding. Absence must look like absence.
"""

from __future__ import annotations

import json
from pathlib import Path

from disruption_index.config import PILLARS, FactorConfig, Universe
from disruption_index.paths import DataLayout


def run_score(factor: FactorConfig, universe: Universe, layout: DataLayout) -> Path:
    out_dir = layout.interim / factor.name
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "scores.jsonl"

    with out.open("w", encoding="utf-8", newline="\n") as fh:
        for company in universe.companies:
            fh.write(
                json.dumps(
                    {
                        "ticker": company.ticker,
                        "name": company.name,
                        "segment": company.segment,
                        "core_task": company.core_task,
                        "pillars": dict.fromkeys(PILLARS),
                        "weights": factor.weights,
                        "V": None,
                        "observable": None,
                        "status": "pending_pillars",  # DVI-008..013
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "\n"
            )
    return out
