"""Index builder (DVI-014) — the published row, and the gate in front of it.

Each published company carries four things: its pillar values, the evidence behind them
(accession + URL), the provenance of every score, and **a falsifiable observable**.

The observable is a hard gate, not a field (§2, §12). A company with no stated way to be
proved wrong is an opinion, and this index does not publish opinions — it is a set of
predictions that the backtest (DVI-016) will grade. Names failing the gate are written to
an `excluded` file with the reason, so an exclusion is visible rather than a silent
shrinking of the universe.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from disruption_index.config import PILLARS, FactorConfig

log = logging.getLogger(__name__)

DEFAULT_EVIDENCE_PER_COMPANY = 3


@dataclass(frozen=True, slots=True)
class IndexRow:
    rank: int | None
    ticker: str
    name: str
    segment: str
    core_task: str
    V: float | None
    pillars: dict[str, float | None]
    pillar_status: dict[str, str]
    contributions: dict[str, float | None]
    observable: str
    fidelity: str | None
    status: str
    evidence: list[dict[str, Any]] = field(default_factory=list)
    provenance: dict[str, Any] = field(default_factory=dict)

    def flat(self) -> dict[str, Any]:
        """One-level view for CSV and Parquet, where nesting has nowhere to go."""
        return {
            "rank": self.rank,
            "ticker": self.ticker,
            "name": self.name,
            "segment": self.segment,
            "V": self.V,
            **{p: self.pillars.get(p) for p in PILLARS},
            **{f"{p}_contribution": self.contributions.get(p) for p in PILLARS},
            "observable": self.observable,
            "fidelity": self.fidelity,
            "status": self.status,
            "evidence_count": len(self.evidence),
            "top_evidence_accession": self.evidence[0]["accession"] if self.evidence else None,
            "top_evidence_url": self.evidence[0]["url"] if self.evidence else None,
            "exposure_datasets": ",".join(self.provenance.get("exposure_versions", {})),
            "filings": ",".join(self.provenance.get("accessions", [])[:5]),
        }


@dataclass(frozen=True, slots=True)
class BuiltIndex:
    rows: list[IndexRow]
    excluded: list[dict[str, Any]]

    @property
    def published(self) -> int:
        return len(self.rows)


def evidence_for(
    evidence: Iterable[Mapping[str, Any]], ticker: str, limit: int
) -> list[dict[str, Any]]:
    """Best quoted passages for a company: newest first, references last.

    A snippet the reviewer can read beats a bare hit, and a bare hit beats nothing — but
    both are citable, so both can appear.
    """
    rows = [row for row in evidence if row.get("ticker") == ticker]
    rows.sort(key=lambda r: (r.get("snippet") is None, -_date_key(str(r.get("filed", "")))))
    return [
        {
            "accession": row.get("accession"),
            "form": row.get("form"),
            "filed": row.get("filed"),
            "section": row.get("section"),
            "url": row.get("url"),
            "keyword": row.get("keyword"),
            "snippet": row.get("snippet"),
        }
        for row in rows[:limit]
    ]


def _date_key(filed: str) -> int:
    digits = filed.replace("-", "")
    return int(digits) if digits.isdigit() else 0


def provenance_for(
    score: Mapping[str, Any], evidence: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Every accession and dataset version this row's numbers can be traced to (§10)."""
    inputs = score.get("pillar_inputs") or {}
    accessions: set[str] = {str(row.get("accession")) for row in evidence if row.get("accession")}
    versions: dict[str, str] = {}
    sources: dict[str, Any] = {}

    for pillar, payload in inputs.items():
        if not isinstance(payload, dict):
            continue
        versions.update(payload.get("exposure_versions") or {})
        for value in (payload.get("sources") or {}).values():
            if isinstance(value, list):
                accessions.update(str(v) for v in value if v)
        for key in ("mix_source", "evidence_accessions", "reviewer", "reviewed_at"):
            if payload.get(key):
                sources.setdefault(pillar, {})[key] = payload[key]
        if isinstance(payload.get("evidence_accessions"), list):
            accessions.update(str(a) for a in payload["evidence_accessions"])

    return {
        "accessions": sorted(a for a in accessions if a),
        "exposure_versions": versions,
        "pillar_sources": sources,
        "normalization": score.get("normalization"),
        "weights": score.get("weights"),
    }


def build_index(
    factor: FactorConfig,
    scores: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]] = (),
    *,
    evidence_per_company: int = DEFAULT_EVIDENCE_PER_COMPANY,
    require_observable: bool = True,
) -> BuiltIndex:
    allowed = set(factor.observables)
    rows: list[IndexRow] = []
    excluded: list[dict[str, Any]] = []

    for score in scores:
        ticker = str(score.get("ticker", ""))
        observable = score.get("observable")

        if require_observable and not observable:
            # The hard gate. No falsifiable observable, no publication.
            excluded.append(
                {
                    "ticker": ticker,
                    "name": score.get("name"),
                    "reason": "no_falsifiable_observable",
                    "V": score.get("V"),
                    "detail": "every published company must state how it can be proved wrong",
                }
            )
            continue
        if observable and allowed and observable not in allowed:
            excluded.append(
                {
                    "ticker": ticker,
                    "name": score.get("name"),
                    "reason": "observable_not_declared_by_factor",
                    "observable": observable,
                    "detail": f"not in {sorted(allowed)}",
                }
            )
            continue

        company_evidence = evidence_for(evidence, ticker, evidence_per_company)
        rows.append(
            IndexRow(
                rank=score.get("rank"),
                ticker=ticker,
                name=str(score.get("name", "")),
                segment=str(score.get("segment", "")),
                core_task=str(score.get("core_task", "")),
                V=score.get("V"),
                pillars=dict(score.get("pillars") or {}),
                pillar_status=dict(score.get("pillar_status") or {}),
                contributions=dict(score.get("contributions") or {}),
                observable=str(observable),
                fidelity=score.get("fidelity"),
                status=str(score.get("status", "")),
                evidence=company_evidence,
                provenance=provenance_for(score, company_evidence),
            )
        )

    rows.sort(key=lambda r: (r.rank is None, r.rank or 0, r.ticker))
    if excluded:
        log.warning(
            "%s: %d company(ies) withheld from publication: %s",
            factor.name,
            len(excluded),
            ", ".join(f"{e['ticker']}({e['reason']})" for e in excluded),
        )
    return BuiltIndex(rows=rows, excluded=excluded)
