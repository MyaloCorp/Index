"""Entity resolution: CIK ↔ ticker ↔ SIC/NAICS ↔ SOC/ISCO (DVI-007).

The hard part (§3.2), and a first-class module rather than glue: everything the Score
stage knows about a company arrives through here.

**Escalating fidelity (§4).** A company's occupation mix is resolved at the best tier the
evidence supports, and the tier is recorded on every row:

1. `industry` — NAICS → BLS OES occupation mix. The automated default; available for
   anything we can map to an industry code.
2. `workforce` — the firm's own disclosed workforce composition (human-capital
   disclosure), supplied as a reviewed override. Better, because it is *this* firm.
3. `segment` — activity/segment-level mix, where segment disclosure supports it. Best,
   because a staffing firm's clerical desk and its engineering desk are not one business.

**Nothing is silently dropped (§12).** A company that resolves at no tier, a SIC with no
NAICS mapping, an occupation code that fits no scheme — each lands in `unmatched.json`
with the reason, because an unresolved name that disappears looks like a name that was
never in the universe.

**Deterministic and traceable.** Every resolved row names where each hop came from:
`universe.yaml`, SEC submissions (with accession), the configured SIC→NAICS table, or a
reviewed override file. Same inputs, same output, byte for byte.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from disruption_index.config import Company, FactorConfig, Universe
from disruption_index.ingest.store import RawStore
from disruption_index.normalize.occupations import canonical
from disruption_index.paths import DataLayout

log = logging.getLogger(__name__)

FUNDAMENTALS_SOURCE = "sec_companyfacts"
FIDELITY_ORDER = ("segment", "workforce", "industry")
"""Best first. `prefer_highest` walks this order and takes the first tier available."""


@dataclass(frozen=True, slots=True)
class Entity:
    ticker: str
    name: str
    cik: str | None
    sic: str | None
    naics: str | None
    fidelity: str | None
    """Tier actually used, or None when the company resolves at no tier."""
    provenance: dict[str, str] = field(default_factory=dict)
    issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CompanyOccupation:
    ticker: str
    occupation_key: str
    weight: float
    fidelity: str
    source: str
    """Exactly which table produced this weight — NAICS + OES vintage, or the override."""


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def load_sic(store: RawStore) -> dict[str, dict[str, str]]:
    """CIK → {sic, entity name, accession} from the stored SEC submissions documents."""
    out: dict[str, dict[str, str]] = {}
    for entry in sorted(store.entries(), key=lambda e: e.fetched_at):
        if entry.meta.get("kind") != "submissions":
            continue
        try:
            payload = json.loads(store.read(entry.digest))
        except (OSError, json.JSONDecodeError):
            log.exception("crosswalk: unreadable submissions blob %s", entry.digest)
            continue
        cik = str(entry.meta.get("cik", "")) or str(payload.get("cik", "")).zfill(10)
        out[cik] = {
            "sic": str(payload.get("sic", "")).strip(),
            "sic_description": str(payload.get("sicDescription", "")).strip(),
            "entity_name": str(payload.get("name", "")).strip(),
            "accession": str(entry.meta.get("accession", "")),
            "source_uri": entry.source_uri,
        }
    return out


def load_sic_to_naics(path: Path | None) -> dict[str, str]:
    """Optional operator-supplied concordance: a CSV of `sic,naics`.

    Not shipped with the repo. A hand-guessed SIC→NAICS table would map companies to the
    wrong industry silently, and a wrong industry is a wrong F score.
    """
    if path is None or not Path(path).exists():
        return {}
    # Comment lines let the file document how to fill itself without a second README.
    text = "\n".join(
        line
        for line in Path(path).read_text(encoding="utf-8-sig").splitlines()
        if not line.lstrip().startswith("#")
    )
    table: dict[str, str] = {}
    for row in csv.DictReader(io.StringIO(text)):
        sic = (row.get("sic") or "").strip()
        naics = (row.get("naics") or "").strip()
        if sic and naics:
            table[sic] = naics
    return table


def load_overrides(path: Path | None) -> dict[str, dict[str, Any]]:
    """Reviewed per-ticker occupation mixes (workforce / segment tiers).

    These come from a human reading a disclosure (DVI-011), which is why they outrank the
    industry default: they describe *this* firm, not its SIC neighbours.
    """
    if path is None or not Path(path).exists():
        return {}
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return payload if isinstance(payload, dict) else {}


def resolve(
    universe: Universe,
    *,
    sic_by_cik: Mapping[str, dict[str, str]],
    ticker_to_cik: Mapping[str, str],
    sic_to_naics: Mapping[str, str],
    industry_mix: Iterable[dict[str, Any]],
    overrides: Mapping[str, dict[str, Any]],
    oes_version: str = "",
) -> tuple[list[Entity], list[CompanyOccupation], list[dict[str, Any]]]:
    mix_by_industry: dict[str, list[tuple[str, float]]] = {}
    for row in industry_mix:
        key = canonical(str(row.get("occupation_code", "")), "soc_2018")
        mix_by_industry.setdefault(str(row.get("industry_code", "")), []).append(
            (key.join_key, float(row.get("weight", 0.0)))
        )

    entities: list[Entity] = []
    occupations: list[CompanyOccupation] = []
    unmatched: list[dict[str, Any]] = []

    for company in universe.companies:
        cik = company.cik or ticker_to_cik.get(company.ticker)
        filing = sic_by_cik.get(cik or "", {})
        sic = filing.get("sic") or None
        naics, naics_source = _resolve_naics(company, sic, sic_to_naics)

        provenance: dict[str, str] = {
            "cik": "universe.yaml" if company.cik else "sec_company_tickers",
        }
        if filing:
            provenance["sic"] = f"sec_submissions:{filing.get('accession', '')}"
        if naics_source:
            provenance["naics"] = naics_source

        issues: list[str] = []
        if cik is None:
            issues.append("no_cik")
        if sic is None:
            issues.append("no_sic")
        if naics is None:
            issues.append("no_naics")

        rows, fidelity, source = _best_mix(
            company, naics, mix_by_industry, overrides, oes_version=oes_version
        )
        if fidelity is None:
            issues.append("no_occupation_mix")
        else:
            provenance["occupation_mix"] = source
            occupations.extend(
                CompanyOccupation(
                    ticker=company.ticker,
                    occupation_key=key,
                    weight=round(weight, 8),
                    fidelity=fidelity,
                    source=source,
                )
                for key, weight in rows
            )

        entities.append(
            Entity(
                ticker=company.ticker,
                name=company.name,
                cik=cik,
                sic=sic,
                naics=naics,
                fidelity=fidelity,
                provenance=provenance,
                issues=tuple(issues),
            )
        )
        if issues:
            # Surfaced for review, never dropped: a name that vanishes reads as a name
            # that was never in the universe.
            unmatched.append(
                {
                    "ticker": company.ticker,
                    "name": company.name,
                    "cik": cik,
                    "sic": sic,
                    "naics": naics,
                    "issues": issues,
                    "resolved_fidelity": fidelity,
                }
            )

    return entities, occupations, unmatched


def _resolve_naics(
    company: Company, sic: str | None, sic_to_naics: Mapping[str, str]
) -> tuple[str | None, str]:
    # Order matters: an operator-checked code in the universe beats a table lookup, and a
    # table lookup beats nothing. We never infer NAICS from a company name.
    declared = company.naics
    if declared:
        return str(declared), "universe.yaml"
    if sic and sic in sic_to_naics:
        return sic_to_naics[sic], "sic_naics_table"
    return None, ""


def _best_mix(
    company: Company,
    naics: str | None,
    mix_by_industry: Mapping[str, list[tuple[str, float]]],
    overrides: Mapping[str, dict[str, Any]],
    *,
    oes_version: str,
) -> tuple[list[tuple[str, float]], str | None, str]:
    override = overrides.get(company.ticker) or {}
    for tier in FIDELITY_ORDER:
        if tier == "industry":
            if naics and mix_by_industry.get(naics):
                return (
                    mix_by_industry[naics],
                    "industry",
                    f"bls_oes@{oes_version}:naics:{naics}",
                )
            continue
        block = override.get(tier)
        if not block:
            continue
        rows = _normalised(block)
        if rows:
            return rows, tier, f"override:{tier}:{company.ticker}"
    return [], None, ""


def _normalised(block: Mapping[str, Any]) -> list[tuple[str, float]]:
    """Override mixes are `{occupation_code: weight}`; renormalise so weights sum to 1."""
    pairs = []
    for code, weight in block.items():
        key = canonical(str(code), "soc_2018")
        try:
            value = float(weight)
        except (TypeError, ValueError):
            log.warning("crosswalk: non-numeric override weight for %s", code)
            continue
        if value > 0:
            pairs.append((key.join_key, value))
    total = sum(w for _, w in pairs)
    return [(key, w / total) for key, w in pairs] if total else []


def run_crosswalk(
    factor: FactorConfig, universe: Universe, layout: DataLayout, config_dir: Path | str = "config"
) -> tuple[Path, Path, Path]:
    store = RawStore(layout.raw, FUNDAMENTALS_SOURCE)
    sic_by_cik = load_sic(store)
    ticker_to_cik = {
        str(e.meta.get("ticker", "")): str(e.meta.get("cik", ""))
        for e in store.entries()
        if e.meta.get("ticker")
    }

    crosswalks = factor.raw.get("crosswalks") or {}
    config_root = Path(config_dir)
    sic_naics_path = _maybe_path(crosswalks.get("sic_naics"), config_root)
    overrides_path = _maybe_path(crosswalks.get("occupation_mix_overrides"), config_root)

    interim = layout.interim / factor.name
    industry_mix = _read_jsonl(interim / "industry_mix.jsonl")
    oes_version = str(industry_mix[0]["version"]) if industry_mix else ""

    entities, occupations, unmatched = resolve(
        universe,
        sic_by_cik=sic_by_cik,
        ticker_to_cik=ticker_to_cik,
        sic_to_naics=load_sic_to_naics(sic_naics_path),
        industry_mix=industry_mix,
        overrides=load_overrides(overrides_path),
        oes_version=oes_version,
    )

    interim.mkdir(parents=True, exist_ok=True)
    entities_path = interim / "entities.jsonl"
    occupations_path = interim / "company_occupation_mix.jsonl"
    unmatched_path = interim / "unmatched.json"

    with entities_path.open("w", encoding="utf-8", newline="\n") as fh:
        for entity in sorted(entities, key=lambda e: e.ticker):
            row = {**asdict(entity), "issues": list(entity.issues)}
            fh.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")

    with occupations_path.open("w", encoding="utf-8", newline="\n") as fh:
        for row_ in sorted(occupations, key=lambda o: (o.ticker, o.occupation_key)):
            fh.write(json.dumps(asdict(row_), sort_keys=True, separators=(",", ":")) + "\n")

    unmatched_path.write_text(
        json.dumps(sorted(unmatched, key=lambda u: str(u["ticker"])), indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    if unmatched:
        log.warning(
            "crosswalk: %d of %d companies need review: %s",
            len(unmatched),
            len(universe.companies),
            ", ".join(str(u["ticker"]) for u in unmatched),
        )
    return entities_path, occupations_path, unmatched_path


def _maybe_path(value: Any, config_root: Path) -> Path | None:
    if not value:
        return None
    path = Path(str(value))
    return path if path.is_absolute() or path.exists() else config_root / path
