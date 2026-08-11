"""Industry → occupation-mix weights from the BLS OES matrix (DVI-005).

This is the default, fully-automated path from "which occupations does AI hit" to "which
industries does that hurt" (fidelity tier 1, §4). Weight = an occupation's share of an
industry's reported employment.

Two things are reported rather than hidden, because the mapping is an approximation and
the index must say so (§10, §12):

* **Suppressed cells.** BLS masks small or disclosive cells with `**`/`*`. Those
  occupations exist; we simply cannot size them. They are counted per industry, and the
  weights that remain are renormalised over *reported* employment only — so a weight means
  "share of the employment we can see", never "share of the industry".
* **Coverage.** Each industry carries how many occupations were reported vs suppressed, so
  the F pillar can down-weight or exclude industries whose mix is mostly invisible.
"""

from __future__ import annotations

import csv
import io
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

SOURCE = "bls_oes"
DEFAULT_COLUMNS = {
    "industry_column": "NAICS",
    "industry_title_column": "NAICS_TITLE",
    "occupation_column": "OCC_CODE",
    "occupation_title_column": "OCC_TITLE",
    "employment_column": "TOT_EMP",
}
# OES rows that aggregate all occupations; including them would double-count the industry.
TOTAL_OCC_CODES = frozenset({"00-0000"})
SUPPRESSED = frozenset({"**", "*", "", "-", "#"})


@dataclass(frozen=True, slots=True)
class MixWeight:
    industry_code: str
    industry_title: str
    occupation_code: str
    occupation_title: str
    employment: float
    weight: float
    """Share of *reported* employment in this industry — see module docstring."""
    version: str


@dataclass(frozen=True, slots=True)
class IndustryCoverage:
    industry_code: str
    industry_title: str
    occupations_reported: int
    occupations_suppressed: int
    reported_employment: float
    total_employment_row: float | None
    """The industry's own 00-0000 total, when published — lets us see what we're missing."""

    @property
    def reported_share(self) -> float | None:
        if not self.total_employment_row:
            return None
        return round(self.reported_employment / self.total_employment_row, 6)


def parse(
    content: bytes, *, version: str, columns: dict[str, str] | None = None
) -> tuple[list[MixWeight], list[IndustryCoverage]]:
    cols = {**DEFAULT_COLUMNS, **(columns or {})}
    text = content.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text), dialect=_dialect(text))

    industries: dict[str, dict[str, Any]] = {}
    for row in reader:
        industry = (row.get(cols["industry_column"]) or "").strip()
        occupation = (row.get(cols["occupation_column"]) or "").strip()
        if not industry or not occupation:
            continue
        bucket = industries.setdefault(
            industry,
            {
                "title": (row.get(cols["industry_title_column"]) or "").strip(),
                "rows": [],
                "suppressed": 0,
                "total_row": None,
            },
        )
        employment = _number(row.get(cols["employment_column"]))

        if occupation in TOTAL_OCC_CODES:
            bucket["total_row"] = employment
            continue
        if employment is None:
            bucket["suppressed"] += 1
            continue
        bucket["rows"].append(
            (occupation, (row.get(cols["occupation_title_column"]) or "").strip(), employment)
        )

    weights: list[MixWeight] = []
    coverage: list[IndustryCoverage] = []
    for industry, bucket in sorted(industries.items()):
        reported = sum(employment for _, _, employment in bucket["rows"])
        for occupation, title, employment in sorted(bucket["rows"]):
            weights.append(
                MixWeight(
                    industry_code=industry,
                    industry_title=bucket["title"],
                    occupation_code=occupation,
                    occupation_title=title,
                    employment=employment,
                    weight=round(employment / reported, 8) if reported else 0.0,
                    version=version,
                )
            )
        coverage.append(
            IndustryCoverage(
                industry_code=industry,
                industry_title=bucket["title"],
                occupations_reported=len(bucket["rows"]),
                occupations_suppressed=bucket["suppressed"],
                reported_employment=reported,
                total_employment_row=bucket["total_row"],
            )
        )

    suppressed = sum(c.occupations_suppressed for c in coverage)
    if suppressed:
        log.info(
            "%s@%s: %d suppressed occupation cells across %d industries",
            SOURCE,
            version,
            suppressed,
            len(coverage),
        )
    return weights, coverage


def run_industry_mix(factor: FactorConfig, layout: DataLayout) -> tuple[Path, Path]:
    store = RawStore(layout.raw, SOURCE)
    block: dict[str, Any] = dict(factor.exposure.get("industry_matrix") or {})

    out_dir = layout.interim / factor.name
    out_dir.mkdir(parents=True, exist_ok=True)
    weights_path = out_dir / "industry_mix.jsonl"
    coverage_path = out_dir / "industry_mix_coverage.json"

    all_coverage: list[dict[str, Any]] = []
    with weights_path.open("w", encoding="utf-8", newline="\n") as fh:
        for entry in _latest_per_record(store.entries()):
            try:
                content = store.read(entry.digest)
            except OSError:
                log.exception("%s: unreadable blob %s", SOURCE, entry.digest)
                continue
            weights, coverage = parse(
                content,
                version=str(entry.meta.get("version", "")),
                columns={k: v for k, v in block.items() if k in DEFAULT_COLUMNS},
            )
            for weight in weights:
                fh.write(json.dumps(asdict(weight), sort_keys=True, separators=(",", ":")) + "\n")
            all_coverage.extend(
                {
                    **asdict(row),
                    "reported_share": row.reported_share,
                    "version": entry.meta.get("version"),
                    "source_uri": entry.source_uri,
                }
                for row in coverage
            )

    coverage_path.write_text(
        json.dumps(all_coverage, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return weights_path, coverage_path


def _number(raw: str | None) -> float | None:
    value = (raw or "").strip()
    if value in SUPPRESSED:
        return None
    try:
        return float(value.replace(",", ""))
    except ValueError:
        return None


def _dialect(text: str) -> type[csv.Dialect] | csv.Dialect:
    try:
        return csv.Sniffer().sniff(text[:4096], delimiters=",\t;|")
    except csv.Error:
        return csv.excel


def _latest_per_record(entries: Iterable[Any]) -> list[Any]:
    latest: dict[str, Any] = {}
    for entry in entries:
        current = latest.get(entry.record_id)
        if current is None or entry.fetched_at >= current.fetched_at:
            latest[entry.record_id] = entry
    return [latest[k] for k in sorted(latest)]
