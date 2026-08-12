"""Parse AI occupational-exposure datasets into one table (DVI-004).

Different authors publish different scales — AIOE is a standardised index that can go
negative, Eloundou's shares run 0-1, ILO uses its own gradient — so raw scores are not
comparable across datasets. We keep the published value *and* a within-dataset percentile,
and the percentile is what the F pillar composes with. Rescaling to a common 0-1 range
would imply the datasets measure the same quantity; they don't.

Column names come from the factor config, not from this file: these are research CSVs
whose headers change between revisions.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from disruption_index.config import FactorConfig
from disruption_index.ingest.store import RawStore
from disruption_index.normalize.occupations import canonical
from disruption_index.paths import DataLayout

log = logging.getLogger(__name__)

SOURCE = "ai_exposure"
DEFAULT_COLUMNS = {
    "occupation_column": "occupation_code",
    "title_column": "occupation_title",
    "score_column": "score",
}


@dataclass(frozen=True, slots=True)
class ExposureScore:
    dataset: str
    version: str
    scheme: str
    occupation_code: str
    """As published by the dataset, unaltered."""
    occupation_key: str
    """Canonical join key, `soc:43-4051` / `isco:2511` — what DVI-005/007 join on."""
    occupation_family: str
    occupation_title: str
    score: float
    percentile: float
    """Rank within this dataset, 0-1. Cross-dataset comparisons use this, never `score`."""


@dataclass(frozen=True, slots=True)
class ExposureCoverage:
    dataset: str
    version: str
    scheme: str
    occupations: int
    skipped_rows: int
    """Rows that produced no score at all."""
    reasons: dict[str, int]
    unrecognised_codes: tuple[str, ...] = ()
    """Scored rows whose occupation code does not fit the declared scheme (§12)."""


def parse(
    content: bytes,
    *,
    dataset: str,
    version: str,
    scheme: str,
    columns: dict[str, str] | None = None,
) -> tuple[list[ExposureScore], ExposureCoverage]:
    cols = {**DEFAULT_COLUMNS, **(columns or {})}
    text = content.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text), dialect=_dialect(text))

    parsed: list[tuple[str, str, float]] = []
    unrecognised: list[str] = []
    reasons: dict[str, int] = {}

    def skip(reason: str) -> None:
        reasons[reason] = reasons.get(reason, 0) + 1

    for row in reader:
        code = (row.get(cols["occupation_column"]) or "").strip()
        raw_score = (row.get(cols["score_column"]) or "").strip()
        if not code:
            skip("missing_occupation_code")
            continue
        try:
            score = float(raw_score.replace(",", ""))
        except ValueError:
            # Suppressed or non-numeric cells are counted, never coerced to zero: a zero
            # would read as "this work is not exposed", which is a claim we cannot make.
            skip("non_numeric_score")
            continue
        if not canonical(code, scheme).recognised:
            # Kept, not dropped: an unrecognised code still carries a score, and DVI-007
            # needs to see it in the unmatched report rather than have it vanish.
            unrecognised.append(code)
            skip("unrecognised_occupation_code")
        parsed.append((code, (row.get(cols["title_column"]) or "").strip(), score))

    scores = _with_percentiles(parsed, dataset=dataset, version=version, scheme=scheme)
    coverage = ExposureCoverage(
        dataset=dataset,
        version=version,
        scheme=scheme,
        occupations=len(scores),
        unrecognised_codes=tuple(sorted(set(unrecognised))),
        skipped_rows=sum(reasons.values()) - len(unrecognised),
        reasons=reasons,
    )
    if reasons:
        log.warning("%s@%s: skipped rows %s", dataset, version, reasons)
    return scores, coverage


def _with_percentiles(
    rows: Sequence[tuple[str, str, float]], *, dataset: str, version: str, scheme: str
) -> list[ExposureScore]:
    if not rows:
        return []
    ordered = sorted(rows, key=lambda r: r[2])
    denominator = max(len(ordered) - 1, 1)
    ranks = {code: i / denominator for i, (code, _, _) in enumerate(ordered)}
    keys = {code: canonical(code, scheme) for code, _, _ in rows}
    return [
        ExposureScore(
            dataset=dataset,
            version=version,
            scheme=scheme,
            occupation_code=code,
            occupation_key=keys[code].join_key,
            occupation_family=keys[code].family,
            occupation_title=title,
            score=score,
            percentile=round(ranks[code], 6),
        )
        for code, title, score in sorted(rows, key=lambda r: r[0])
    ]


def run_exposure(factor: FactorConfig, layout: DataLayout) -> tuple[Path, Path]:
    store = RawStore(layout.raw, SOURCE)
    blocks: dict[str, Any] = dict(factor.exposure.get("datasets") or {})

    out_dir = layout.interim / factor.name
    out_dir.mkdir(parents=True, exist_ok=True)
    scores_path = out_dir / "exposure.jsonl"
    coverage_path = out_dir / "exposure_coverage.json"

    coverages: list[dict[str, Any]] = []
    with scores_path.open("w", encoding="utf-8", newline="\n") as fh:
        for entry in _latest_per_record(store.entries()):
            dataset = str(entry.meta.get("dataset", ""))
            block = blocks.get(dataset) or {}
            try:
                content = store.read(entry.digest)
            except OSError:
                log.exception("%s: unreadable blob %s", SOURCE, entry.digest)
                continue
            scores, coverage = parse(
                content,
                dataset=dataset,
                version=str(entry.meta.get("version", "")),
                scheme=str(block.get("scheme") or entry.meta.get("scheme") or "unknown"),
                columns={k: v for k, v in block.items() if k in DEFAULT_COLUMNS},
            )
            for score in scores:
                fh.write(json.dumps(asdict(score), sort_keys=True, separators=(",", ":")) + "\n")
            coverages.append({**asdict(coverage), "source_uri": entry.source_uri})

    coverage_path.write_text(
        json.dumps(coverages, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return scores_path, coverage_path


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
