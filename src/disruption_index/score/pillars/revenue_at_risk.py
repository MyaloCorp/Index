"""R pillar — Revenue-at-Risk (DVI-010).

What share of revenue *is* the automatable task? A fraction in [0, 1], read at the
sharpest disclosure available (§4):

1. **segment** — the firm reports revenue by segment and a reviewer has mapped which
   segments are the exposed activity. This is a measured share of actual revenue.
2. **workforce** — the firm discloses workforce composition; the exposed share of *labour*
   is used as the proxy for the exposed share of revenue. Defensible precisely because
   these firms bill by the seat-hour: labour mix and revenue mix are close to the same
   thing here, and that assumption is recorded on the row.
3. **industry** — the OES occupation mix for the firm's industry. A prior, not a
   measurement: it describes the firm's SIC neighbours.

Tiers 2 and 3 both compute "share of the mix in exposed occupations", where exposed means
an exposure percentile at or above a configured threshold. The threshold is a judgement,
so it travels with the score.

A sharper tier always wins: a firm that tells you its segments should never be scored off
its industry's average. Which tier was used, and why the others were unavailable, is
recorded on every row.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_EXPOSED_PERCENTILE = 0.7
TIERS = ("segment", "workforce", "industry")


@dataclass(frozen=True, slots=True)
class RevenueAtRisk:
    value: float | None
    status: str
    inputs: dict[str, Any] = field(default_factory=dict)


def exposed_occupations(
    exposure_rows: Sequence[Mapping[str, Any]],
    *,
    dataset: str = "",
    threshold: float = DEFAULT_EXPOSED_PERCENTILE,
) -> set[str]:
    """Occupation keys at or above the exposure threshold, for the chosen dataset."""
    chosen = dataset or _primary_dataset(exposure_rows)
    return {
        str(row.get("occupation_key"))
        for row in exposure_rows
        if (not chosen or row.get("dataset") == chosen)
        and float(row.get("percentile", 0.0)) >= threshold
    }


def _primary_dataset(rows: Sequence[Mapping[str, Any]]) -> str:
    names = sorted({str(r.get("dataset")) for r in rows if r.get("dataset")})
    return names[0] if names else ""


def share_from_mix(
    mix: Sequence[Mapping[str, Any]], exposed: set[str]
) -> tuple[float | None, float]:
    """Weight of the mix sitting in exposed occupations, and the total weight seen."""
    total = sum(float(row.get("weight", 0.0)) for row in mix)
    if not total:
        return None, 0.0
    hit = sum(
        float(row.get("weight", 0.0)) for row in mix if str(row.get("occupation_key")) in exposed
    )
    return round(hit / total, 6), round(total, 6)


def share_from_segments(
    segments: Sequence[Mapping[str, Any]],
) -> tuple[float | None, dict[str, Any]]:
    """Exposed revenue / total revenue, from reviewed segment disclosure.

    Each segment carries `revenue` and `exposed` (bool or 0-1 share of that segment which
    is the automatable task), so a partially-exposed segment is not rounded to all or none.
    """
    total = 0.0
    exposed_revenue = 0.0
    detail: list[dict[str, Any]] = []
    for segment in segments:
        try:
            revenue = float(segment.get("revenue", 0.0))
        except (TypeError, ValueError):
            log.warning("R: non-numeric segment revenue in %r", segment)
            continue
        raw_share = segment.get("exposed", 0)
        share = 1.0 if raw_share is True else 0.0 if raw_share is False else float(raw_share or 0)
        total += revenue
        exposed_revenue += revenue * share
        detail.append(
            {"segment": segment.get("name", ""), "revenue": revenue, "exposed_share": share}
        )
    if not total:
        return None, {"segments": detail}
    return round(exposed_revenue / total, 6), {
        "segments": detail,
        "segment_revenue_total": round(total, 6),
        "segment_revenue_exposed": round(exposed_revenue, 6),
    }


def revenue_at_risk(
    mix: Sequence[Mapping[str, Any]],
    exposure_rows: Sequence[Mapping[str, Any]],
    *,
    segments: Sequence[Mapping[str, Any]] = (),
    config: Mapping[str, Any] | None = None,
) -> RevenueAtRisk:
    settings = dict(config or {})
    threshold = float(settings.get("exposed_percentile", DEFAULT_EXPOSED_PERCENTILE))
    dataset = str(settings.get("dataset") or "")
    exposed = exposed_occupations(exposure_rows, dataset=dataset, threshold=threshold)

    audit: dict[str, Any] = {
        "exposed_percentile_threshold": threshold,
        "exposed_occupations": len(exposed),
        "exposure_dataset": dataset or _primary_dataset(exposure_rows),
        "tiers_available": [],
    }

    # Sharpest first. A firm that reports its segments is never scored off its industry.
    if segments:
        value, detail = share_from_segments(segments)
        audit["tiers_available"].append("segment")
        if value is not None:
            return RevenueAtRisk(
                value,
                "ok",
                {**audit, **detail, "fidelity": "segment", "basis": "segment_revenue"},
            )

    mix_fidelity = str(mix[0].get("fidelity", "")) if mix else ""
    if mix and mix_fidelity in ("workforce", "industry"):
        audit["tiers_available"].append(mix_fidelity)
        if not exposed:
            return RevenueAtRisk(None, "no_exposure_data", audit)
        value, total_weight = share_from_mix(mix, exposed)
        if value is None:
            return RevenueAtRisk(None, "no_occupation_mix", audit)
        return RevenueAtRisk(
            value,
            "ok",
            {
                **audit,
                "fidelity": mix_fidelity,
                "basis": "labour_share_proxy",
                "mix_weight_seen": total_weight,
                "mix_source": mix[0].get("source"),
                # Stated, not buried: at these firms revenue is billed per seat-hour, so
                # labour share stands in for revenue share until segments say otherwise.
                "assumption": "exposed labour share proxies exposed revenue share",
            },
        )

    return RevenueAtRisk(None, "no_revenue_disclosure", audit)
