"""Stage 3 — Score.

Factor-agnostic. This module loads the factor's plugin (DVI-008), asks it for pillars per
company, composites with the configured weights, and writes the result. Pillar arithmetic
belongs to the plugin; weighting and normalization belong here, shared by every factor.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from disruption_index.config import PILLARS, FactorConfig, Universe
from disruption_index.paths import DataLayout
from disruption_index.score.composite import composite_index, weight_provenance
from disruption_index.score.factors import ai_screen_work as _ai_screen_work  # noqa: F401
from disruption_index.score.plugin import (
    PillarResult,
    ScoreContext,
    available_factors,
    create_factor,
    rank_percentile,
)

log = logging.getLogger(__name__)

__all__ = ["run_score", "available_factors", "ScoreRow"]


@dataclass(frozen=True, slots=True)
class ScoreRow:
    ticker: str
    name: str
    segment: str
    core_task: str
    pillars: dict[str, float | None]
    pillar_status: dict[str, str]
    pillar_inputs: dict[str, Any]
    weights: dict[str, float]
    contributions: dict[str, float | None]
    """w x pillar — which pillar drove V, without recomputing anything."""
    V: float | None
    """0-100. None when any pillar is missing."""
    blend: float | None
    """Pre-normalization weighted blend, so V stays explainable."""
    rank: int | None
    normalization: str
    status: str
    observable: str | None = None
    factor: str = ""
    fidelity: str | None = None
    inputs: dict[str, Any] = field(default_factory=dict)


def run_score(
    factor: FactorConfig,
    universe: Universe,
    layout: DataLayout,
    config_dir: str = "config",
) -> Path:
    plugin = create_factor(factor)
    ctx = ScoreContext(factor, universe, layout, config_dir)
    normalization = str((factor.pillars or {}).get("normalization") or "none")

    computed: list[tuple[Any, dict[str, PillarResult]]] = [
        (company, dict(plugin.pillars(company, ctx))) for company in universe.companies
    ]
    if normalization == "rank_percentile":
        computed = _rank_normalise(computed)

    composed = composite_index(
        [(company.ticker, pillars) for company, pillars in computed],
        factor.weights,
        normalization=str((factor.pillars or {}).get("composite_normalization") or "scale"),
    )

    rows: list[ScoreRow] = []
    for (company, pillars), composite_row in zip(computed, composed, strict=True):
        mix = ctx.rows_for("company_occupation_mix", company.ticker)
        rows.append(
            ScoreRow(
                ticker=company.ticker,
                name=company.name,
                segment=company.segment,
                core_task=company.core_task,
                pillars={p: pillars[p].value for p in PILLARS},
                pillar_status={p: pillars[p].status for p in PILLARS},
                pillar_inputs={p: pillars[p].inputs for p in PILLARS},
                weights=factor.weights,
                contributions=composite_row.contributions,
                V=composite_row.V,
                blend=composite_row.blend,
                rank=composite_row.rank,
                normalization=composite_row.normalization,
                status=composite_row.status,
                observable=plugin.observable(company, ctx),
                factor=factor.name,
                fidelity=mix[0]["fidelity"] if mix else None,
            )
        )

    out_dir = layout.interim / factor.name
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "scores.jsonl"
    with out.open("w", encoding="utf-8", newline="\n") as fh:
        for row in sorted(rows, key=lambda r: r.ticker):
            fh.write(json.dumps(asdict(row), sort_keys=True, separators=(",", ":")) + "\n")

    queue = getattr(plugin, "review_queue", None)
    if queue:
        # A pillar that needs a human is only honest if the human is actually given the
        # evidence. The queue is regenerated every run, so it never drifts from the data.
        (out_dir / "i_review_queue.json").write_text(
            json.dumps(sorted(queue, key=lambda q: str(q["ticker"])), indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )

    (out_dir / "weights.json").write_text(
        json.dumps(
            weight_provenance(factor.weights, factor.pillars or {}), indent=2, sort_keys=True
        )
        + "\n",
        encoding="utf-8",
    )

    scored = sum(1 for row in rows if row.V is not None)
    log.info("%s: %d/%d companies fully scored", factor.name, scored, len(rows))
    return out


def _rank_normalise(
    computed: list[tuple[Any, dict[str, PillarResult]]],
) -> list[tuple[Any, dict[str, PillarResult]]]:
    """Rank each pillar across the universe before compositing.

    Pillars arrive in different units — a margin, an exposure index, a leverage ratio —
    so blending raw values would weight whichever pillar happens to have the widest scale.
    """
    for pillar in PILLARS:
        ranked = rank_percentile([p[pillar].value if p[pillar].ok else None for _, p in computed])
        for (_, pillars), value in zip(computed, ranked, strict=True):
            current = pillars[pillar]
            if current.ok:
                pillars[pillar] = PillarResult(
                    value=value,
                    status=current.status,
                    inputs={**current.inputs, "raw_value": current.value},
                    notes=current.notes,
                )
    return computed
