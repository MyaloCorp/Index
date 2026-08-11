"""Stage 2 — Normalize.

Full entity resolution is DVI-007. What exists today is the honest part: an inventory of
what ingest actually landed, so downstream stages read one interim index instead of
walking `data/raw/` themselves (raw stays append-only and untouched).
"""

from __future__ import annotations

import json
from pathlib import Path

from disruption_index.config import FactorConfig, Universe
from disruption_index.ingest.store import RawStore
from disruption_index.normalize.crosswalk import run_crosswalk
from disruption_index.normalize.evidence import SOURCE as EVIDENCE_SOURCE
from disruption_index.normalize.evidence import run_evidence
from disruption_index.normalize.exposure import SOURCE as EXPOSURE_SOURCE
from disruption_index.normalize.exposure import run_exposure
from disruption_index.normalize.fundamentals import SOURCE as FUNDAMENTALS_SOURCE
from disruption_index.normalize.fundamentals import run_fundamentals
from disruption_index.normalize.industry_mix import SOURCE as INDUSTRY_MIX_SOURCE
from disruption_index.normalize.industry_mix import run_industry_mix
from disruption_index.normalize.prices import SOURCE as PRICES_SOURCE
from disruption_index.normalize.prices import run_prices
from disruption_index.paths import DataLayout


def run_normalize(
    factor: FactorConfig,
    layout: DataLayout,
    universe: Universe | None = None,
    config_dir: str = "config",
) -> Path:
    out_dir = layout.interim / factor.name
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "raw_index.jsonl"

    with out.open("w", encoding="utf-8", newline="\n") as fh:
        for source in factor.sources:
            store = RawStore(layout.raw, source)
            for entry in store.entries():
                fh.write(
                    json.dumps(
                        {
                            "source": source,
                            "record_id": entry.record_id,
                            "digest": entry.digest,
                            "cursor": entry.cursor,
                            "source_uri": entry.source_uri,
                            "fetched_at": entry.fetched_at,
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    + "\n"
                )

    if FUNDAMENTALS_SOURCE in factor.sources:
        run_fundamentals(factor, layout)
    if EVIDENCE_SOURCE in factor.sources:
        run_evidence(factor, layout)
    if EXPOSURE_SOURCE in factor.sources:
        run_exposure(factor, layout)
    if INDUSTRY_MIX_SOURCE in factor.sources:
        run_industry_mix(factor, layout)
    if PRICES_SOURCE in factor.sources:
        run_prices(factor, layout)

    # Last: entity resolution reads what the parsers above produced (DVI-007).
    if universe is not None:
        run_crosswalk(factor, universe, layout, config_dir)
    return out
