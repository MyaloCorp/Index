"""Extract fundamentals from raw EDGAR company-facts documents (DVI-002).

Parsing lives here, not in the adapter: `data/raw/` keeps the verbatim document, so when
a tag mapping turns out to be wrong we re-derive from the stored bytes instead of
re-downloading a document the SEC may since have restated.

Two honesty constraints:

* **Tag drift is normal.** Filers move between `Revenues`,
  `RevenueFromContractWithCustomerExcludingAssessedTax`, and friends. Each metric has an
  ordered candidate list; we record which tag actually produced the number, and a metric
  we cannot find is reported as missing rather than silently dropped or zero-filled.
* **company-facts is dimensionless.** It carries consolidated values only — no segment
  axes. Segment-level revenue-at-risk (DVI-010) needs filing-level XBRL, so this module
  reports `segments: unavailable` instead of pretending a company total is a segment.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from disruption_index.config import FactorConfig
from disruption_index.ingest.store import RawStore
from disruption_index.paths import DataLayout

log = logging.getLogger(__name__)

SOURCE = "sec_companyfacts"

# Ordered candidates per metric: first tag present wins, and we record which one it was.
TAG_MAP: dict[str, tuple[tuple[str, str], ...]] = {
    "revenue": (
        ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
        ("us-gaap", "Revenues"),
        ("us-gaap", "SalesRevenueNet"),
        ("us-gaap", "SalesRevenueServicesNet"),
    ),
    "cost_of_revenue": (
        ("us-gaap", "CostOfRevenue"),
        ("us-gaap", "CostOfServices"),
        ("us-gaap", "CostOfGoodsAndServicesSold"),
    ),
    "gross_profit": (("us-gaap", "GrossProfit"),),
    "operating_income": (("us-gaap", "OperatingIncomeLoss"),),
    "sg_and_a": (
        ("us-gaap", "SellingGeneralAndAdministrativeExpense"),
        ("us-gaap", "GeneralAndAdministrativeExpense"),
    ),
    # Fixed-cost proxies: what the firm still owes when billable hours fall.
    "ppe_net": (("us-gaap", "PropertyPlantAndEquipmentNet"),),
    "operating_lease_liability": (
        ("us-gaap", "OperatingLeaseLiabilityNoncurrent"),
        ("us-gaap", "OperatingLeaseLiability"),
    ),
    # Leverage — the X pillar's core.
    "long_term_debt": (("us-gaap", "LongTermDebtNoncurrent"), ("us-gaap", "LongTermDebt")),
    "debt_current": (("us-gaap", "LongTermDebtCurrent"), ("us-gaap", "DebtCurrent")),
    "assets": (("us-gaap", "Assets"),),
    "equity": (("us-gaap", "StockholdersEquity"),),
    # Denominator for revenue-per-employee, the headline falsifiable observable.
    "employees": (("dei", "EntityNumberOfEmployees"),),
}

PERIODIC_FORMS = frozenset({"10-K", "10-Q", "20-F", "40-F"})


@dataclass(frozen=True, slots=True)
class Fact:
    cik: str
    ticker: str
    metric: str
    taxonomy: str
    tag: str
    unit: str
    start: str | None
    end: str
    value: float
    fy: int | None
    fp: str | None
    form: str
    accession: str
    filed: str


@dataclass(frozen=True, slots=True)
class Coverage:
    cik: str
    ticker: str
    entity: str
    found: dict[str, str]
    """metric -> the tag that actually produced it (tag drift, made visible)."""
    missing: tuple[str, ...]
    facts: int
    segments: str = "unavailable: company-facts carries no segment axes (see DVI-010)"


def extract(
    document: dict[str, Any], *, cik: str = "", ticker: str = ""
) -> tuple[list[Fact], Coverage]:
    facts_root = document.get("facts") or {}
    cik = cik or str(document.get("cik", "")).zfill(10)
    entity = str(document.get("entityName", ""))

    rows: dict[tuple[str, str, str | None, str, str], Fact] = {}
    found: dict[str, str] = {}
    missing: list[str] = []

    for metric, candidates in TAG_MAP.items():
        chosen = next(
            (
                (taxonomy, tag)
                for taxonomy, tag in candidates
                if (facts_root.get(taxonomy) or {}).get(tag)
            ),
            None,
        )
        if chosen is None:
            missing.append(metric)
            continue
        taxonomy, tag = chosen
        found[metric] = f"{taxonomy}:{tag}"
        entry = facts_root[taxonomy][tag]

        for unit, observations in (entry.get("units") or {}).items():
            for obs in observations:
                form = str(obs.get("form", ""))
                if form not in PERIODIC_FORMS or obs.get("val") is None or not obs.get("end"):
                    continue
                key = (metric, unit, obs.get("start"), str(obs["end"]), form)
                existing = rows.get(key)
                filed = str(obs.get("filed", ""))
                # Restatements: the later filing supersedes for the same period.
                if existing is not None and existing.filed >= filed:
                    continue
                rows[key] = Fact(
                    cik=cik,
                    ticker=ticker,
                    metric=metric,
                    taxonomy=taxonomy,
                    tag=tag,
                    unit=unit,
                    start=obs.get("start"),
                    end=str(obs["end"]),
                    value=float(obs["val"]),
                    fy=obs.get("fy"),
                    fp=obs.get("fp"),
                    form=form,
                    accession=str(obs.get("accn", "")),
                    filed=filed,
                )

    if missing:
        log.warning("%s (%s): metrics not found: %s", ticker or cik, entity, ", ".join(missing))

    ordered = sorted(rows.values(), key=lambda f: (f.metric, f.end, f.unit, f.form))
    return ordered, Coverage(
        cik=cik,
        ticker=ticker,
        entity=entity,
        found=found,
        missing=tuple(missing),
        facts=len(ordered),
    )


def run_fundamentals(factor: FactorConfig, layout: DataLayout) -> tuple[Path, Path]:
    """Read every stored company-facts blob and write facts + a coverage report."""
    store = RawStore(layout.raw, SOURCE)
    out_dir = layout.interim / factor.name
    out_dir.mkdir(parents=True, exist_ok=True)
    facts_path = out_dir / "fundamentals.jsonl"
    coverage_path = out_dir / "fundamentals_coverage.json"

    all_coverage: list[dict[str, Any]] = []
    with facts_path.open("w", encoding="utf-8", newline="\n") as fh:
        for entry in _latest_per_record(store.entries()):
            try:
                document = json.loads(store.read(entry.digest))
            except (OSError, json.JSONDecodeError):
                log.exception("%s: unreadable blob %s", SOURCE, entry.digest)
                continue
            facts, coverage = extract(
                document,
                cik=str(entry.meta.get("cik", "")),
                ticker=str(entry.meta.get("ticker", "")),
            )
            for fact in facts:
                fh.write(json.dumps(asdict(fact), sort_keys=True, separators=(",", ":")) + "\n")
            all_coverage.append(
                {
                    **asdict(coverage),
                    "missing": list(coverage.missing),
                    "source_accession": entry.meta.get("accession"),
                    "source_uri": entry.source_uri,
                    "fetched_at": entry.fetched_at,
                }
            )

    coverage_path.write_text(
        json.dumps(sorted(all_coverage, key=lambda c: str(c["ticker"])), indent=2) + "\n",
        encoding="utf-8",
    )
    return facts_path, coverage_path


def _latest_per_record(entries: Iterable[Any]) -> list[Any]:
    """One document per company: the most recently fetched blob for each record_id."""
    latest: dict[str, Any] = {}
    for entry in entries:
        current = latest.get(entry.record_id)
        if current is None or entry.fetched_at >= current.fetched_at:
            latest[entry.record_id] = entry
    return [latest[k] for k in sorted(latest)]
