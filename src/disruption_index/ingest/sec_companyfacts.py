"""SEC EDGAR XBRL company-facts adapter (DVI-002) — fundamentals for the R and X pillars.

Free, no key, no quota beyond politeness: a descriptive User-Agent and ≤10 req/s (§4).

Two endpoints, for one reason. `companyfacts` returns a company's *entire* XBRL history in
one document, so fetching it tells you nothing about whether anything changed. `submissions`
is the cheap check: it names the latest filing. We read that first and only pull the big
document when the latest filing is newer than this CIK's cursor — which is what makes the
quarterly refresh incremental instead of a full re-download every run.

Cursor: `"<filingDate>|<accessionNumber>"`, per CIK. Date first on purpose — an accession
number's leading block is the *filer agent's* CIK, so accession numbers do not sort
chronologically on their own.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from disruption_index.config import Universe, load_universe
from disruption_index.ingest.base import Adapter, AdapterContext, CursorValue, RawRecord
from disruption_index.ingest.http import HttpResponse, PoliteClient
from disruption_index.ingest.registry import register

log = logging.getLogger(__name__)

TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"

# Periodic reports only. 8-Ks and ownership forms move the cursor without carrying the
# fundamentals we came for.
PERIODIC_FORMS = frozenset({"10-K", "10-Q", "20-F", "40-F", "10-K/A", "10-Q/A"})


class SecCompanyFactsAdapter(Adapter):
    source = "sec_companyfacts"

    def __init__(
        self,
        universe: Universe,
        *,
        user_agent: str = "",
        client: PoliteClient | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        self.universe = universe
        self.user_agent = user_agent
        self.cache_dir = cache_dir
        self._injected = client
        self._cik_to_ticker: dict[str, str] = {}

    # ------------------------------------------------------------------ wiring

    @property
    def client(self) -> PoliteClient:
        if self._injected is None:
            self._injected = PoliteClient(self.user_agent, cache_dir=self.cache_dir)
        return self._injected

    def partitions(self) -> Sequence[str]:
        """One cursor per CIK — see `Adapter.partitions` for why this can't be global."""
        return sorted(self.ticker_map())

    def ticker_map(self) -> dict[str, str]:
        """CIK -> ticker, resolved once. Other SEC adapters reuse this (DVI-003)."""
        if not self._cik_to_ticker:
            self._cik_to_ticker = self._resolve_ciks()
        return self._cik_to_ticker

    def _resolve_ciks(self) -> dict[str, str]:
        """Ticker → CIK from SEC's own mapping, so no CIK is ever hand-copied.

        Full crosswalk duties (SIC/NAICS/SOC) belong to DVI-007; this is the minimum
        needed to address the fundamentals endpoints.
        """
        wanted = {c.ticker: c for c in self.universe.companies}
        resolved = {
            c.cik: c.ticker for c in self.universe.companies if c.cik
        }  # explicit override wins
        unresolved = {t for t in wanted if t not in resolved.values()}
        if not unresolved:
            return resolved

        payload = self.client.get(TICKER_MAP_URL).json()
        rows = payload.values() if isinstance(payload, dict) else payload
        for row in rows:
            ticker = str(row.get("ticker", "")).upper()
            if ticker in unresolved:
                resolved[str(row["cik_str"]).zfill(10)] = ticker

        missing = unresolved - set(resolved.values())
        if missing:
            # Report, never silently drop (§10): a ticker SEC doesn't know is a universe
            # bug — a rename, a delisting, or a foreign listing — and we want to see it.
            log.warning("%s: no CIK for %s", self.source, ", ".join(sorted(missing)))
        return resolved

    # ------------------------------------------------------------------- fetch

    def fetch(
        self, since: CursorValue | None = None, *, partition: str | None = None
    ) -> Iterator[RawRecord]:
        if partition is None:
            for cik in self.partitions():
                yield from self.fetch(since, partition=cik)
            return

        cik = partition
        ticker = self._cik_to_ticker.get(cik, "")
        submissions_url = SUBMISSIONS_URL.format(cik=cik)
        submissions = self.client.get(submissions_url)
        latest = _latest_periodic_filing(submissions)
        if latest is None:
            log.warning("%s[%s]: no periodic filings found", self.source, cik)
            return

        cursor = f"{latest['filed']}|{latest['accn']}"
        if not self.is_newer(cursor, since):
            # The whole point of the submissions pre-check: nothing new, so the large
            # company-facts document is never requested.
            log.debug("%s[%s]: up to date at %s", self.source, cik, since)
            return

        # The submissions document is stored too: it carries SIC, the entity's name, and
        # the filing history the crosswalk (DVI-007) resolves industry from. We already
        # paid for the request; discarding it would mean fetching it again later.
        yield RawRecord(
            record_id=f"CIK{cik}|submissions",
            cursor=cursor,
            content=submissions.content,
            source_uri=submissions_url,
            content_type="application/json",
            meta={
                "cik": cik,
                "ticker": ticker,
                "accession": latest["accn"],
                "filed": latest["filed"],
                "form": latest["form"],
                "kind": "submissions",
            },
        )

        url = COMPANYFACTS_URL.format(cik=cik)
        response = self.client.get(url)
        yield RawRecord(
            record_id=f"CIK{cik}",
            cursor=cursor,
            content=response.content,
            source_uri=url,
            content_type="application/json",
            meta={
                "cik": cik,
                "ticker": ticker,
                "accession": latest["accn"],
                "filed": latest["filed"],
                "form": latest["form"],
                "report_date": latest.get("report", ""),
                "kind": "companyfacts",
            },
        )


def _latest_periodic_filing(response: HttpResponse) -> dict[str, str] | None:
    """Newest periodic filing in the submissions document, or None if there is none."""
    try:
        payload = response.json()
    except json.JSONDecodeError:
        return None
    recent = ((payload or {}).get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    if not forms:
        return None

    best: dict[str, str] | None = None
    for i, form in enumerate(forms):
        if form not in PERIODIC_FORMS:
            continue
        candidate = {
            "form": form,
            "accn": _at(recent, "accessionNumber", i),
            "filed": _at(recent, "filingDate", i),
            "report": _at(recent, "reportDate", i),
        }
        if not candidate["accn"] or not candidate["filed"]:
            continue
        if best is None or (candidate["filed"], candidate["accn"]) > (best["filed"], best["accn"]):
            best = candidate
    return best


def _at(recent: dict[str, Any], field: str, index: int) -> str:
    values = recent.get(field) or []
    return str(values[index]) if index < len(values) else ""


@register("sec_companyfacts")
def _factory(ctx: AdapterContext) -> Adapter:
    universe = ctx.universe if isinstance(ctx.universe, Universe) else load_universe(ctx.config_dir)
    return SecCompanyFactsAdapter(universe, user_agent=ctx.user_agent, cache_dir=ctx.cache_dir)
