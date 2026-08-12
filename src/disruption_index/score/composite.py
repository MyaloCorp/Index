"""Composite V + the weighting/normalization engine (DVI-013).

    V(c,f) = 100 · normalize( w_F·F + w_R·R + w_I·I + w_X·X )

Factor-agnostic on purpose: the blend, the scaling, and the ranking are shared, and the
only factor-specific thing is the weights, which live in the factor config. Changing a
weight is a reviewable config diff (§7.3) that re-ranks deterministically — no code moves,
which is what makes a methodology change auditable after the fact.

**On `normalize`.** The default is `scale` — the pillars are already 0-1, so the blend is
already 0-1 and V is just ×100. That keeps V *comparable across runs*, which the backtest
(DVI-016) depends on: a company must be able to score 71 in March and 64 in June and have
that mean something. `rank_percentile` and `minmax` are available and re-rank within a
single run's universe, but both make V a statement about today's peer group rather than
about the company, so they are opt-in and recorded on every row.

Each row keeps the pillar values *and* each pillar's contribution (w·value), so a reader
can see which pillar drove the score without recomputing anything — and so the later
weight-learning work (§11) has the decomposition it needs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from disruption_index.config import PILLARS
from disruption_index.score.plugin import PillarResult, composite, rank_percentile

NORMALIZATIONS = ("scale", "rank_percentile", "minmax")
DEFAULT_NORMALIZATION = "scale"


@dataclass(frozen=True, slots=True)
class CompositeRow:
    ticker: str
    V: float | None
    """0-100, or None when any pillar is missing."""
    status: str
    rank: int | None = None
    """1 = most vulnerable among the fully-scored names. None when V is None."""
    blend: float | None = None
    """The pre-normalization weighted blend, kept so V stays explainable."""
    contributions: dict[str, float | None] = field(default_factory=dict)
    normalization: str = DEFAULT_NORMALIZATION


def contributions(
    pillars: Mapping[str, PillarResult], weights: Mapping[str, float]
) -> dict[str, float | None]:
    """w·value per pillar — which pillar actually drove the score."""
    out: dict[str, float | None] = {}
    for pillar in PILLARS:
        result = pillars.get(pillar)
        out[pillar] = (
            None
            if result is None or not result.ok or result.value is None
            else round(weights[pillar] * result.value, 8)
        )
    return out


def _normalise(blends: Sequence[float | None], how: str) -> list[float | None]:
    if how == "rank_percentile":
        return rank_percentile(blends)
    if how == "minmax":
        present = [b for b in blends if b is not None]
        if not present:
            return [None] * len(blends)
        low, high = min(present), max(present)
        span = high - low
        # A universe where every name blends identically has no spread to stretch; saying
        # "all 100" would be a claim about the world, so it stays at the blend itself.
        if span == 0:
            return [None if b is None else b for b in blends]
        return [None if b is None else round((b - low) / span, 8) for b in blends]
    return list(blends)


def composite_index(
    scored: Sequence[tuple[str, Mapping[str, PillarResult]]],
    weights: Mapping[str, float],
    *,
    normalization: str = DEFAULT_NORMALIZATION,
) -> list[CompositeRow]:
    """Blend, normalize, scale to 0-100, and rank the whole universe in one pass."""
    how = normalization if normalization in NORMALIZATIONS else DEFAULT_NORMALIZATION

    blends: list[float | None] = []
    statuses: list[str] = []
    for _, pillars in scored:
        value, status = composite(pillars, weights)
        blends.append(value)
        statuses.append(status)

    normalised = _normalise(blends, how)
    values = [None if v is None else round(100.0 * v, 6) for v in normalised]

    # Rank only the fully-scored names. A company missing a pillar has no place in an
    # ordering of vulnerability — it has not been assessed.
    order = sorted(
        (i for i, v in enumerate(values) if v is not None),
        key=lambda i: (-(values[i] or 0.0), scored[i][0]),
    )
    ranks: dict[int, int] = {index: position + 1 for position, index in enumerate(order)}

    rows: list[CompositeRow] = []
    for i, (ticker, pillars) in enumerate(scored):
        blend = blends[i]
        rows.append(
            CompositeRow(
                ticker=ticker,
                V=values[i],
                status=statuses[i],
                rank=ranks.get(i),
                blend=None if blend is None else round(blend, 8),
                contributions=contributions(pillars, weights),
                normalization=how,
            )
        )
    return rows


def weight_provenance(
    weights: Mapping[str, float], pillars_config: Mapping[str, Any]
) -> dict[str, Any]:
    """What the weights were, and what they are still waiting on.

    Weights are priors until the backtest earns better ones (DVI-016); saying so on the
    row keeps a prior from hardening into a finding just because it got published.
    """
    return {
        "weights": {p: weights[p] for p in PILLARS},
        "weights_sum": round(sum(weights[p] for p in PILLARS), 8),
        "weights_source": "config/factors/<factor>.yaml pillars.weights",
        "weights_status": str(pillars_config.get("weights_status") or "prior_pending_backtest"),
        "normalization": str(
            pillars_config.get("composite_normalization") or DEFAULT_NORMALIZATION
        ),
    }
