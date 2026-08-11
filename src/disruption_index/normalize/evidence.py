"""Build the per-company evidence corpus from stored EDGAR full-text results (DVI-003).

Each snippet carries accession + URL + section so the published index can cite it (§5,
§10) and the human-in-loop `I` review (DVI-011) can judge the claim in context rather
than trusting a keyword count.

Snippet provenance is explicit. A hit whose document was not fetched yields a *reference*
row (`snippet: null`, `snippet_source: "search_hit_only"`) instead of an invented excerpt —
the filing is still citable, we just haven't read it yet.
"""

from __future__ import annotations

import html
import json
import logging
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from disruption_index.config import FactorConfig
from disruption_index.ingest.store import ManifestEntry, RawStore
from disruption_index.paths import DataLayout

log = logging.getLogger(__name__)

SOURCE = "sec_fulltext"
DEFAULT_CONTEXT_CHARS = 600

# Section headings as filers actually write them. Used to label where a snippet sits,
# which is most of what makes a risk-factor mention different from a boilerplate one.
SECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("risk_factors", re.compile(r"item\s*1a\W", re.I)),
    ("mdna", re.compile(r"item\s*7\W", re.I)),
    ("business", re.compile(r"item\s*1\W", re.I)),
    ("human_capital", re.compile(r"human\s+capital", re.I)),
    ("legal_proceedings", re.compile(r"item\s*3\W", re.I)),
)

_TAG_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>|<[^>]+>", re.S | re.I)
_WS_RE = re.compile(r"[\s ]+")


@dataclass(frozen=True, slots=True)
class Evidence:
    ticker: str
    cik: str
    keyword: str
    accession: str
    form: str
    filed: str
    url: str
    section: str
    snippet: str | None
    snippet_source: str
    char_offset: int | None = None


def to_text(document: bytes) -> str:
    """HTML → plain text. Deliberately crude: NLP upgrades are on the roadmap (§11)."""
    decoded = document.decode("utf-8", errors="replace")
    return _WS_RE.sub(" ", html.unescape(_TAG_RE.sub(" ", decoded))).strip()


def section_at(text: str, offset: int) -> str:
    """Label a match by the nearest preceding section heading."""
    prefix = text[:offset]
    best_name, best_pos = "unknown", -1
    for name, pattern in SECTION_PATTERNS:
        for match in pattern.finditer(prefix):
            if match.start() > best_pos:
                best_name, best_pos = name, match.start()
    return best_name


def snippets(
    text: str, keyword: str, *, context: int = DEFAULT_CONTEXT_CHARS, limit: int = 5
) -> Iterator[tuple[str, int, str]]:
    """Yield (snippet, offset, section) for each occurrence, newest-first order preserved."""
    for count, match in enumerate(re.finditer(re.escape(keyword), text, re.I)):
        if count >= limit:
            return
        start = max(0, match.start() - context // 2)
        end = min(len(text), match.end() + context // 2)
        yield text[start:end].strip(), match.start(), section_at(text, match.start())


def run_evidence(factor: FactorConfig, layout: DataLayout) -> tuple[Path, Path]:
    store = RawStore(layout.raw, SOURCE)
    entries = list(store.entries())
    context = int(factor.evidence.get("snippet_context_chars") or DEFAULT_CONTEXT_CHARS)
    wanted_sections = set(factor.evidence.get("sections") or ())

    documents = {e.record_id: e for e in entries if e.meta.get("kind") == "document"}
    rows: list[Evidence] = []

    for entry in entries:
        if entry.meta.get("kind") != "search_response":
            continue
        keyword = str(entry.meta.get("keyword", ""))
        try:
            payload = json.loads(store.read(entry.digest))
        except (OSError, json.JSONDecodeError):
            log.exception("%s: unreadable search response %s", SOURCE, entry.digest)
            continue
        for hit in _hit_rows(payload):
            rows.extend(
                _evidence_for_hit(
                    store=store,
                    documents=documents,
                    entry=entry,
                    hit=hit,
                    keyword=keyword,
                    context=context,
                )
            )

    kept = [
        r for r in rows if not wanted_sections or r.section in wanted_sections or r.snippet is None
    ]
    dropped = len(rows) - len(kept)
    if dropped:
        log.info("%s: %d snippets outside configured sections", SOURCE, dropped)

    out_dir = layout.interim / factor.name
    out_dir.mkdir(parents=True, exist_ok=True)
    evidence_path = out_dir / "evidence.jsonl"
    with evidence_path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in sorted(kept, key=lambda r: (r.ticker, r.filed, r.keyword, r.char_offset or 0)):
            fh.write(json.dumps(asdict(row), sort_keys=True, separators=(",", ":")) + "\n")

    coverage_path = out_dir / "evidence_coverage.json"
    coverage_path.write_text(
        json.dumps(_coverage(kept, dropped=dropped), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return evidence_path, coverage_path


def _evidence_for_hit(
    *,
    store: RawStore,
    documents: dict[str, ManifestEntry],
    entry: ManifestEntry,
    hit: dict[str, str],
    keyword: str,
    context: int,
) -> list[Evidence]:
    ticker = str(entry.meta.get("ticker", ""))
    cik = str(entry.meta.get("cik", ""))
    accession, form, filed = hit["accession"], hit["form"], hit["filed"]

    def row(
        *,
        url: str,
        section: str,
        snippet: str | None,
        snippet_source: str,
        offset: int | None = None,
    ) -> Evidence:
        return Evidence(
            ticker=ticker,
            cik=cik,
            keyword=keyword,
            accession=accession,
            form=form,
            filed=filed,
            url=url,
            section=section,
            snippet=snippet,
            snippet_source=snippet_source,
            char_offset=offset,
        )

    doc_entry = documents.get(f"{accession}|{hit['document']}")
    if doc_entry is None:
        return [
            row(
                url=_filing_index_url(cik, accession),
                section="unknown",
                snippet=None,
                snippet_source="search_hit_only",
            )
        ]

    try:
        text = to_text(store.read(doc_entry.digest))
    except OSError:
        log.exception("%s: unreadable document %s", SOURCE, doc_entry.digest)
        return []

    found = [
        row(
            url=doc_entry.source_uri,
            section=section,
            snippet=snippet,
            snippet_source="document",
            offset=offset,
        )
        for snippet, offset, section in snippets(text, keyword, context=context)
    ]
    if found:
        return found
    # The search index matched but our text extraction did not — say so rather than
    # dropping a filing the SEC says is relevant.
    return [
        row(
            url=doc_entry.source_uri,
            section="unknown",
            snippet=None,
            snippet_source="document_no_match",
        )
    ]


def _hit_rows(payload: Any) -> list[dict[str, str]]:
    from disruption_index.ingest.sec_fulltext import _hits

    return _hits(payload if isinstance(payload, dict) else {})


def _filing_index_url(cik: str, accession: str) -> str:
    return (
        f"https://www.sec.gov/Archives/edgar/data/{int(cik or 0)}/"
        f"{accession.replace('-', '')}/{accession}-index.htm"
    )


def _coverage(rows: Sequence[Evidence], *, dropped: int) -> dict[str, Any]:
    by_ticker: dict[str, dict[str, Any]] = {}
    for row in rows:
        bucket = by_ticker.setdefault(
            row.ticker or row.cik,
            {"snippets": 0, "references_only": 0, "keywords": set(), "sections": set()},
        )
        bucket["keywords"].add(row.keyword)
        if row.snippet is None:
            bucket["references_only"] += 1
        else:
            bucket["snippets"] += 1
            bucket["sections"].add(row.section)
    return {
        "companies": {
            ticker: {
                "snippets": data["snippets"],
                "references_only": data["references_only"],
                "keywords": sorted(data["keywords"]),
                "sections": sorted(data["sections"]),
            }
            for ticker, data in sorted(by_ticker.items())
        },
        "snippets_outside_configured_sections": dropped,
    }


def iter_evidence(path: Path) -> Iterable[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
