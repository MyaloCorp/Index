"""F pillar — Factor Severity (DVI-009).

Two questions, multiplied:

    F = exposure-weighted severity  ×  secular discount

**Severity** is the company's own occupation mix (DVI-007, at the best fidelity available)
weighted by published occupation exposure (DVI-004). It answers "how automatable is the
work this firm sells", and nothing else.

**The secular discount** answers "is this actually happening, or is it a news cycle".
The distinction is the same one as permanent vs temporary business impairment (§2): a
capability that keeps arriving quarter after quarter is a structural change; a burst of
mentions in one quarter is a sentiment event. So:

* evidence is classified as **impact** (a customer replacing seats, headcount cut,
  repricing) or **capability** (a model got better) — leading-indicator discipline (§2);
* impact evidence spread across many quarters is *secular* and carries full weight;
* impact evidence concentrated in one quarter is *transient* and is damped;
* capability evidence alone cannot carry F. A benchmark is not adoption.

Absence of evidence is not evidence of a durable trend either: with nothing observed, the
discount falls back to the damped level rather than assuming the disruption is underway.

Everything that went into the number is recorded — dataset versions, OES vintage, fidelity
tier, matched weight, quarters counted — so F is reproducible from the audit trail (§10).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_HYPE_DAMPING = 0.5
DEFAULT_TREND_WINDOW_QUARTERS = 8
DEFAULT_MIN_COVERAGE = 0.5

# Evidence classes. Impact = someone changed what they buy or how many people they employ.
# Capability = a system got better. Only the first is a leading indicator of revenue loss.
DEFAULT_SIGNAL_CLASSES: dict[str, tuple[str, ...]] = {
    "impact": (
        "headcount reduction",
        "attrition",
        "automation",
        "pricing pressure",
        "outcome-based pricing",
        "seat-based",
        "labor arbitrage",
    ),
    "capability": (
        "artificial intelligence",
        "generative ai",
        "machine learning",
        "large language model",
    ),
}


@dataclass(frozen=True, slots=True)
class SeverityResult:
    value: float | None
    status: str
    inputs: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TrendDecomposition:
    secular_share: float
    """Fraction of the trend window in which impact evidence appeared."""
    transient_share: float
    discount: float
    impact_mentions: int
    capability_mentions: int
    quarters_with_impact: int
    quarters_in_window: int
    basis: str
    """Which branch produced the discount — the reason, in one word."""


def quarter_of(filed: str) -> str:
    """`2025-08-06` → `2025Q3`. Coarse on purpose: a quarter is the reporting cadence."""
    year, month = int(filed[:4]), int(filed[5:7])
    return f"{year}Q{(month - 1) // 3 + 1}"


def classify(keyword: str, classes: Mapping[str, Sequence[str]]) -> str | None:
    needle = keyword.strip().lower()
    for label, terms in classes.items():
        if any(needle == term.lower() for term in terms):
            return label
    for label, terms in classes.items():
        if any(term.lower() in needle for term in terms):
            return label
    return None


def decompose_trend(
    evidence: Sequence[Mapping[str, Any]],
    *,
    classes: Mapping[str, Sequence[str]] | None = None,
    window_quarters: int = DEFAULT_TREND_WINDOW_QUARTERS,
    hype_damping: float = DEFAULT_HYPE_DAMPING,
) -> TrendDecomposition:
    """Split observed evidence into a durable trend and a hype spike."""
    classes = classes or DEFAULT_SIGNAL_CLASSES

    impact_quarters: dict[str, int] = {}
    capability = 0
    for row in evidence:
        filed = str(row.get("filed") or "")
        if len(filed) < 7:
            continue
        label = classify(str(row.get("keyword") or ""), classes)
        if label == "impact":
            impact_quarters[quarter_of(filed)] = impact_quarters.get(quarter_of(filed), 0) + 1
        elif label == "capability":
            capability += 1

    impact_total = sum(impact_quarters.values())
    observed_quarters = len(impact_quarters)

    if impact_total == 0:
        # Capability headlines alone, or nothing at all. Neither is adoption, so F rests
        # on the damped floor rather than on a story.
        basis = "capability_only" if capability else "no_evidence"
        return TrendDecomposition(
            secular_share=0.0,
            transient_share=1.0,
            discount=hype_damping,
            impact_mentions=0,
            capability_mentions=capability,
            quarters_with_impact=0,
            quarters_in_window=window_quarters,
            basis=basis,
        )

    # Persistence, not volume: eight mentions in one quarter is a news cycle; one mention
    # in each of six quarters is a trend.
    secular_share = min(observed_quarters / window_quarters, 1.0)
    transient_share = 1.0 - secular_share
    discount = secular_share + hype_damping * transient_share
    return TrendDecomposition(
        secular_share=round(secular_share, 6),
        transient_share=round(transient_share, 6),
        discount=round(discount, 6),
        impact_mentions=impact_total,
        capability_mentions=capability,
        quarters_with_impact=observed_quarters,
        quarters_in_window=window_quarters,
        basis="impact_evidence",
    )


def exposure_index(
    exposure_rows: Sequence[Mapping[str, Any]], *, dataset: str = ""
) -> tuple[dict[str, float], dict[str, str]]:
    """occupation_key → percentile for the chosen dataset, plus the versions used."""
    chosen = dataset or _primary_dataset(exposure_rows)
    index: dict[str, float] = {}
    versions: dict[str, str] = {}
    for row in exposure_rows:
        if chosen and row.get("dataset") != chosen:
            continue
        key = str(row.get("occupation_key") or "")
        if not key:
            continue
        index[key] = float(row.get("percentile", 0.0))
        versions[str(row.get("dataset"))] = str(row.get("version", ""))
    return index, versions


def _primary_dataset(rows: Sequence[Mapping[str, Any]]) -> str:
    names = sorted({str(r.get("dataset")) for r in rows if r.get("dataset")})
    return names[0] if names else ""


def severity(
    mix: Sequence[Mapping[str, Any]],
    exposure_rows: Sequence[Mapping[str, Any]],
    *,
    dataset: str = "",
    min_coverage: float = DEFAULT_MIN_COVERAGE,
) -> tuple[float | None, dict[str, Any]]:
    """Exposure-weighted severity over the company's occupation mix."""
    index, versions = exposure_index(exposure_rows, dataset=dataset)
    matched_weight = 0.0
    weighted = 0.0
    total_weight = 0.0

    for row in mix:
        weight = float(row.get("weight", 0.0))
        total_weight += weight
        percentile = index.get(str(row.get("occupation_key") or ""))
        if percentile is None:
            continue
        matched_weight += weight
        weighted += weight * percentile

    coverage = matched_weight / total_weight if total_weight else 0.0
    audit = {
        "exposure_dataset": dataset or _primary_dataset(exposure_rows),
        "exposure_versions": versions,
        "occupations_in_mix": len(mix),
        "matched_weight": round(coverage, 6),
        "fidelity": mix[0].get("fidelity") if mix else None,
        "mix_source": mix[0].get("source") if mix else None,
    }
    if not mix or not index:
        return None, {**audit, "reason": "no_exposure_data"}
    if coverage < min_coverage:
        # Renormalising over a third of the workforce would state a company-wide severity
        # we did not measure. Report the gap instead.
        return None, {**audit, "reason": f"exposure_coverage_below_{min_coverage}"}
    return round(weighted / matched_weight, 6), audit


def factor_severity(
    mix: Sequence[Mapping[str, Any]],
    exposure_rows: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
    *,
    config: Mapping[str, Any] | None = None,
) -> SeverityResult:
    """F = severity × secular discount, with the whole derivation attached."""
    settings = dict(config or {})
    raw, audit = severity(
        mix,
        exposure_rows,
        dataset=str(settings.get("dataset") or ""),
        min_coverage=float(settings.get("min_coverage", DEFAULT_MIN_COVERAGE)),
    )
    trend = decompose_trend(
        evidence,
        classes=settings.get("signal_classes") or DEFAULT_SIGNAL_CLASSES,
        window_quarters=int(settings.get("trend_window_quarters", DEFAULT_TREND_WINDOW_QUARTERS)),
        hype_damping=float(settings.get("hype_damping", DEFAULT_HYPE_DAMPING)),
    )
    inputs = {
        **audit,
        "raw_severity": raw,
        "secular_share": trend.secular_share,
        "transient_share": trend.transient_share,
        "discount": trend.discount,
        "discount_basis": trend.basis,
        "impact_mentions": trend.impact_mentions,
        "capability_mentions": trend.capability_mentions,
        "quarters_with_impact": trend.quarters_with_impact,
        "trend_window_quarters": trend.quarters_in_window,
    }
    if raw is None:
        return SeverityResult(None, str(audit.get("reason", "no_exposure_data")), inputs)
    return SeverityResult(round(raw * trend.discount, 6), "ok", inputs)
