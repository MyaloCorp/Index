"""X pillar — Financial Fragility (DVI-012), the downside amplifier.

Given that revenue falls, how hard does it land? Four components, each a scale-free ratio
so companies of different sizes are comparable:

* **operating leverage** — SG&A plus lease and property commitments against revenue. The
  costs that keep arriving after the billable hours stop.
* **balance-sheet leverage** — total debt against assets. Debt service does not renegotiate
  because demand fell.
* **customer concentration** — top-customer revenue share. Not in XBRL; supplied as
  reviewed disclosure or left absent.
* **contract duration** — how quickly revenue can reprice against the firm. Also reviewed
  disclosure: short contracts repricing every quarter are fragile, multi-year backlog is not.

They are combined multiplicatively, not additively:

    X = 1 - Π (1 - component)

because fragilities *compound*. A firm that is both highly levered and reprices quarterly
is worse than the sum of those two facts, which is exactly what "amplifies the downside"
(§5) means. An average would let one strong component cancel another.

Components with no data are skipped and named. Below a minimum count, X is `None` — a
single ratio is not a fragility assessment.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_MIN_COMPONENTS = 2
MAX_COMPONENT = 0.99
"""No single axis may pin X at 1.0 — that would erase whatever the other axes said."""

# Half-points, not hard caps: a ratio equal to its half-point scores 0.5 on that axis, and
# the curve saturates smoothly above it (`ratio / (ratio + half_point)`). A hard cap would
# make every badly-levered firm identical, which is precisely the discrimination we want.
DEFAULT_HALF_POINTS: dict[str, float] = {
    "operating_leverage": 0.60,  # fixed-ish cost / revenue
    "debt_leverage": 0.60,  # total debt / assets
    "customer_concentration": 0.50,  # top-customer share of revenue
    "contract_duration": 24.0,  # months of contracted revenue; shorter = more fragile
}
PERIODIC_PREFERENCE = ("10-K", "20-F", "40-F", "10-Q")


@dataclass(frozen=True, slots=True)
class Fragility:
    value: float | None
    status: str
    inputs: dict[str, Any] = field(default_factory=dict)


def latest_metric(facts: Sequence[Mapping[str, Any]], metric: str) -> Mapping[str, Any] | None:
    """Most recent reported value for a metric, preferring annual over quarterly."""
    candidates = [row for row in facts if row.get("metric") == metric]
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda row: (
            str(row.get("end", "")),
            -PERIODIC_PREFERENCE.index(str(row.get("form")))
            if str(row.get("form")) in PERIODIC_PREFERENCE
            else -99,
            str(row.get("filed", "")),
        ),
    )


def _value(facts: Sequence[Mapping[str, Any]], metric: str) -> tuple[float | None, str]:
    row = latest_metric(facts, metric)
    if row is None:
        return None, ""
    try:
        return float(row["value"]), str(row.get("accession", ""))
    except (KeyError, TypeError, ValueError):
        return None, ""


def _saturating(ratio: float, half_point: float) -> float:
    """`ratio / (ratio + half_point)` — 0 at zero, 0.5 at the half-point, →1 above."""
    ratio = max(ratio, 0.0)
    if half_point <= 0:
        return 0.0
    return min(ratio / (ratio + half_point), MAX_COMPONENT)


def components(
    facts: Sequence[Mapping[str, Any]],
    *,
    disclosure: Mapping[str, Any] | None = None,
    half_points: Mapping[str, float] | None = None,
) -> tuple[dict[str, float], dict[str, Any]]:
    """Each component in 0-1, plus the ratios and filings they came from."""
    limits = {**DEFAULT_HALF_POINTS, **(half_points or {})}
    disclosed = dict(disclosure or {})
    scores: dict[str, float] = {}
    audit: dict[str, Any] = {"ratios": {}, "sources": {}, "missing": []}

    revenue, revenue_accn = _value(facts, "revenue")
    assets, assets_accn = _value(facts, "assets")
    sgna, sgna_accn = _value(facts, "sg_and_a")
    ppe, _ = _value(facts, "ppe_net")
    leases, _ = _value(facts, "operating_lease_liability")
    long_term_debt, debt_accn = _value(facts, "long_term_debt")
    current_debt, _ = _value(facts, "debt_current")

    fixed_cost = sum(v for v in (sgna, ppe, leases) if v is not None)
    if revenue and (sgna is not None or ppe is not None or leases is not None):
        ratio = fixed_cost / revenue
        scores["operating_leverage"] = round(_saturating(ratio, limits["operating_leverage"]), 6)
        audit["ratios"]["fixed_cost_to_revenue"] = round(ratio, 6)
        audit["sources"]["operating_leverage"] = sorted({a for a in (sgna_accn, revenue_accn) if a})
    else:
        audit["missing"].append("operating_leverage")

    debt = sum(v for v in (long_term_debt, current_debt) if v is not None)
    if assets and (long_term_debt is not None or current_debt is not None):
        ratio = debt / assets
        scores["debt_leverage"] = round(_saturating(ratio, limits["debt_leverage"]), 6)
        audit["ratios"]["debt_to_assets"] = round(ratio, 6)
        audit["sources"]["debt_leverage"] = sorted({a for a in (debt_accn, assets_accn) if a})
    else:
        audit["missing"].append("debt_leverage")

    concentration = disclosed.get("top_customer_share")
    if concentration is not None:
        scores["customer_concentration"] = round(
            _saturating(float(concentration), limits["customer_concentration"]), 6
        )
        audit["ratios"]["top_customer_share"] = float(concentration)
        audit["sources"]["customer_concentration"] = disclosed.get("source", "reviewed_disclosure")
    else:
        # Not an XBRL concept; absent means unknown, never "not concentrated".
        audit["missing"].append("customer_concentration")

    months = disclosed.get("weighted_contract_months")
    if months is not None:
        # Inverted: a long backlog is protection, a quarterly renewal is exposure. At the
        # half-point (default 24 months) this scores 0.5, and it falls from there.
        half = limits["contract_duration"]
        scores["contract_duration"] = round(
            min(half / (half + max(float(months), 0.0)), MAX_COMPONENT), 6
        )
        audit["ratios"]["weighted_contract_months"] = float(months)
        audit["sources"]["contract_duration"] = disclosed.get("source", "reviewed_disclosure")
    else:
        audit["missing"].append("contract_duration")

    return scores, audit


def fragility(
    facts: Sequence[Mapping[str, Any]],
    *,
    disclosure: Mapping[str, Any] | None = None,
    config: Mapping[str, Any] | None = None,
) -> Fragility:
    settings = dict(config or {})
    scores, audit = components(
        facts,
        disclosure=disclosure,
        half_points=settings.get("half_points") or settings.get("caps"),
    )
    minimum = int(settings.get("min_components", DEFAULT_MIN_COMPONENTS))

    audit["components"] = {k: round(v, 6) for k, v in sorted(scores.items())}
    audit["components_used"] = len(scores)
    audit["min_components"] = minimum
    audit["combination"] = "1 - product(1 - component)"
    audit["half_points"] = {
        k: v
        for k, v in {
            **DEFAULT_HALF_POINTS,
            **(settings.get("half_points") or settings.get("caps") or {}),
        }.items()
    }

    if len(scores) < minimum:
        return Fragility(None, f"insufficient_components:{len(scores)}<{minimum}", audit)

    survival = 1.0
    for value in scores.values():
        survival *= 1.0 - value
    return Fragility(round(1.0 - survival, 6), "ok", audit)
