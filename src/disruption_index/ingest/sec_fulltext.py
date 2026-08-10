"""SEC EDGAR full-text search adapter (DVI-003) — qualitative evidence for I and F.

`efts.sec.gov` indexes filing text within about a minute of publication and is free (§4).
It answers "which filings say this", not "what did they say" — the response carries
accession, form, and date, but not the passage. So this adapter does two things:

1. stores each search response verbatim (the hit list is itself evidence of what was
   searched, when, and what matched);
2. when `evidence.fetch_documents` is on, stores the matched primary documents verbatim
   too, because the human-in-loop `I` review (DVI-011) needs the surrounding paragraph,
   not a keyword count.

Everything about *what* to search — keywords, forms, hit caps — comes from the factor
config. Tuning the query must never mean editing this file.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from disruption_index.config import FactorConfig, Universe, load_factor, load_universe
from disruption_index.ingest.base import Adapter, AdapterContext, CursorValue, RawRecord
from disruption_index.ingest.http import PoliteClient
from disruption_index.ingest.registry import register
from disruption_index.ingest.sec_companyfacts import SecCompanyFactsAdapter

log = logging.getLogger(__name__)

EFTS_URL = "https://efts.sec.gov/LATEST/search-index"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accn_nodash}/{document}"
DEFAULT_FORMS = ("10-K", "10-Q", "20-F")


class SecFullTextAdapter(Adapter):
    source = "sec_fulltext"

    def __init__(
        self,
        universe: Universe,
        factor: FactorConfig,
        *,
        user_agent: str = "",
        client: PoliteClient | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        self.universe = universe
        self.factor = factor
        self.user_agent = user_agent
        self.cache_dir = cache_dir
        self._injected = client
        self._cik_to_ticker: dict[str, str] = {}

    # ---------------------------------------------------------------- config

    @property
    def keywords(self) -> Sequence[str]:
        return tuple(self.factor.evidence.get("keywords") or ())

    @property
    def forms(self) -> Sequence[str]:
        return tuple(self.factor.evidence.get("forms") or DEFAULT_FORMS)

    @property
    def max_hits(self) -> int:
        return int(self.factor.evidence.get("max_hits_per_company") or 50)

    @property
    def fetch_documents(self) -> bool:
        return bool(self.factor.evidence.get("fetch_documents", True))

    @property
    def client(self) -> PoliteClient:
        if self._injected is None:
            self._injected = PoliteClient(self.user_agent, cache_dir=self.cache_dir)
        return self._injected

    # ------------------------------------------------------------ partitions

    def partitions(self) -> Sequence[str]:
        if not self._cik_to_ticker:
            # Reuse DVI-002's resolver: one ticker->CIK convention for all SEC sources.
            resolver = SecCompanyFactsAdapter(self.universe, client=self.client)
            self._cik_to_ticker = dict(resolver.ticker_map())
        return sorted(self._cik_to_ticker)

    # ----------------------------------------------------------------- fetch

    def fetch(
        self, since: CursorValue | None = None, *, partition: str | None = None
    ) -> Iterator[RawRecord]:
        if partition is None:
            for cik in self.partitions():
                yield from self.fetch(since, partition=cik)
            return

        cik = partition
        ticker = self._cik_to_ticker.get(cik, "")
        if not self.keywords:
            log.warning(
                "%s: factor %s configures no evidence keywords", self.source, self.factor.name
            )
            return

        seen_documents: set[tuple[str, str]] = set()
        for keyword in self.keywords:
            payload, content = self._search(cik, keyword)
            hits = _hits(payload)
            if not hits:
                continue

            yield RawRecord(
                record_id=f"CIK{cik}|{keyword}",
                cursor=_max_cursor(hits),
                content=content,
                source_uri=f"{EFTS_URL}?q=%22{keyword}%22&ciks={cik}",
                content_type="application/json",
                meta={
                    "cik": cik,
                    "ticker": ticker,
                    "keyword": keyword,
                    "hit_count": len(hits),
                    "kind": "search_response",
                },
            )

            if not self.fetch_documents:
                continue
            for hit in hits[: self.max_hits]:
                key = (hit["accession"], hit["document"])
                if not hit["document"] or key in seen_documents:
                    continue
                seen_documents.add(key)
                yield from self._document(cik, ticker, keyword, hit)

    def _search(self, cik: str, keyword: str) -> tuple[dict[str, Any], bytes]:
        response = self.client.get(
            EFTS_URL,
            params={
                "q": f'"{keyword}"',
                "ciks": cik,
                "forms": ",".join(self.forms),
            },
        )
        try:
            payload = response.json()
        except json.JSONDecodeError:
            log.warning("%s[%s]: non-JSON search response for %r", self.source, cik, keyword)
            return {}, response.content
        return payload if isinstance(payload, dict) else {}, response.content

    def _document(
        self, cik: str, ticker: str, keyword: str, hit: dict[str, str]
    ) -> Iterator[RawRecord]:
        url = ARCHIVE_URL.format(
            cik=str(int(cik)),  # archive paths use the unpadded CIK
            accn_nodash=hit["accession"].replace("-", ""),
            document=hit["document"],
        )
        try:
            response = self.client.get(url)
        except Exception:
            # A missing exhibit must not cost us the rest of this company's evidence.
            log.warning("%s[%s]: could not fetch %s", self.source, cik, url, exc_info=True)
            return
        yield RawRecord(
            record_id=f"{hit['accession']}|{hit['document']}",
            cursor=f"{hit['filed']}|{hit['accession']}",
            content=response.content,
            source_uri=url,
            content_type=response.content_type or "text/html",
            meta={
                "cik": cik,
                "ticker": ticker,
                "accession": hit["accession"],
                "form": hit["form"],
                "filed": hit["filed"],
                "matched_keyword": keyword,
                "kind": "document",
            },
        )


def _hits(payload: dict[str, Any]) -> list[dict[str, str]]:
    raw_hits = ((payload.get("hits") or {}).get("hits")) or []
    out: list[dict[str, str]] = []
    for hit in raw_hits:
        source = hit.get("_source") or {}
        # `_id` is "<accession>:<primary document>".
        accession, _, document = str(hit.get("_id", "")).partition(":")
        if not accession:
            continue
        out.append(
            {
                "accession": accession,
                "document": document,
                "form": str(source.get("root_form") or source.get("file_type") or ""),
                "filed": str(source.get("file_date") or ""),
                "display_name": "; ".join(source.get("display_names") or []),
            }
        )
    return out


def _max_cursor(hits: Sequence[dict[str, str]]) -> str:
    return max(f"{h['filed']}|{h['accession']}" for h in hits)


@register("sec_fulltext")
def _factory(ctx: AdapterContext) -> Adapter:
    universe = ctx.universe if isinstance(ctx.universe, Universe) else load_universe(ctx.config_dir)
    factor = (
        ctx.factor
        if isinstance(ctx.factor, FactorConfig)
        else load_factor("ai_screen_work", ctx.config_dir)
    )
    return SecFullTextAdapter(universe, factor, user_agent=ctx.user_agent, cache_dir=ctx.cache_dir)
