"""Daily prices/returns adapter (DVI-006) — the backtest's outcome variable.

The index is a set of falsifiable predictions; this is what they are scored against
(DVI-016). Free default is **Stooq** (no key, daily CSV); **Tiingo** is the optional paid
accelerant behind the same interface, chosen by `prices.provider` in config. Swapping them
is a config edit — no engine change (§4).

One cursor per ticker (the last bar date we hold), so the daily cron asks each name only
for the days it is missing. A ticker that is halted, delisted, or simply has no new bars
yields nothing and cannot disturb the others.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator, Sequence
from datetime import date, timedelta
from pathlib import Path

from disruption_index.config import FactorConfig, Universe, load_factor, load_universe
from disruption_index.ingest.base import Adapter, AdapterContext, CursorValue, RawRecord
from disruption_index.ingest.http import PoliteClient
from disruption_index.ingest.registry import register

log = logging.getLogger(__name__)

SOURCE = "prices"
STOOQ_URL = "https://stooq.com/q/d/l/"
TIINGO_URL = "https://api.tiingo.com/tiingo/daily/{ticker}/prices"
DEFAULT_START = "2015-01-01"
PROVIDERS = ("stooq", "tiingo")


class PricesConfigError(ValueError):
    pass


class PricesAdapter(Adapter):
    source = SOURCE

    def __init__(
        self,
        universe: Universe,
        *,
        provider: str = "stooq",
        start: str = DEFAULT_START,
        market_suffix: str = "us",
        api_key: str = "",
        user_agent: str = "",
        client: PoliteClient | None = None,
        cache_dir: Path | None = None,
        today: date | None = None,
    ) -> None:
        if provider not in PROVIDERS:
            raise PricesConfigError(f"unknown prices provider {provider!r}; known: {PROVIDERS}")
        if provider == "tiingo" and not api_key:
            raise PricesConfigError("tiingo needs an API key — set TIINGO_API_KEY")
        self.universe = universe
        self.provider = provider
        self.start = start
        self.market_suffix = market_suffix
        self.api_key = api_key
        self.user_agent = user_agent
        self.cache_dir = cache_dir
        self._injected = client
        self._today = today

    @property
    def client(self) -> PoliteClient:
        if self._injected is None:
            # Stooq is not SEC; it has no published rate limit, but we stay polite anyway.
            self._injected = PoliteClient(
                self.user_agent or "DVI research bot (set DVI_USER_AGENT)",
                cache_dir=self.cache_dir,
            )
        return self._injected

    def partitions(self) -> Sequence[str]:
        return [c.ticker for c in self.universe.companies]

    def fetch(
        self, since: CursorValue | None = None, *, partition: str | None = None
    ) -> Iterator[RawRecord]:
        if partition is None:
            for ticker in self.partitions():
                yield from self.fetch(since, partition=ticker)
            return

        ticker = partition
        start = _next_day(since) if since else self.start
        end = (self._today or date.today()).isoformat()
        if start > end:
            log.debug("%s[%s]: already current at %s", SOURCE, ticker, since)
            return

        url, params = self._request(ticker, start, end)
        response = self.client.get(url, params=params)
        last = _last_date(response.content, self.provider)
        if last is None:
            # No new bars (weekend, holiday, halted name). Nothing to store, cursor holds.
            log.debug("%s[%s]: no bars for %s..%s", SOURCE, ticker, start, end)
            return

        yield RawRecord(
            record_id=f"{ticker}@{last}",
            cursor=last,
            content=response.content,
            source_uri=response.url,
            content_type="text/csv" if self.provider == "stooq" else "application/json",
            meta={
                "ticker": ticker,
                "provider": self.provider,
                "window_start": start,
                "window_end": end,
                "last_bar": last,
            },
        )

    def _request(self, ticker: str, start: str, end: str) -> tuple[str, dict[str, str]]:
        if self.provider == "stooq":
            return STOOQ_URL, {
                "s": f"{ticker.lower()}.{self.market_suffix}",
                "i": "d",
                "d1": start.replace("-", ""),
                "d2": end.replace("-", ""),
            }
        return TIINGO_URL.format(ticker=ticker.lower()), {
            "startDate": start,
            "endDate": end,
            "format": "json",
            "token": self.api_key,
        }


def _next_day(cursor: str) -> str:
    return (date.fromisoformat(cursor) + timedelta(days=1)).isoformat()


def _last_date(content: bytes, provider: str) -> str | None:
    """Newest bar date in the payload, or None when the provider returned no rows."""
    text = content.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    if provider == "stooq":
        rows = [line for line in text.splitlines()[1:] if line.strip()]
        dates = [line.split(",", 1)[0].strip() for line in rows]
        dates = [d for d in dates if len(d) == 10 and d[4] == "-"]
        return max(dates) if dates else None

    import json

    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, list) or not payload:
        return None
    dates = [str(row.get("date", ""))[:10] for row in payload if row.get("date")]
    return max(dates) if dates else None


@register(SOURCE)
def _factory(ctx: AdapterContext) -> Adapter:
    universe = ctx.universe if isinstance(ctx.universe, Universe) else load_universe(ctx.config_dir)
    factor = (
        ctx.factor
        if isinstance(ctx.factor, FactorConfig)
        else load_factor("ai_screen_work", ctx.config_dir)
    )
    block = factor.raw.get("prices") or {}
    provider = str(block.get("provider") or "stooq")
    return PricesAdapter(
        universe,
        provider=provider,
        start=str(block.get("start") or DEFAULT_START),
        market_suffix=str(block.get("market_suffix") or "us"),
        api_key=os.environ.get("TIINGO_API_KEY", ""),
        user_agent=ctx.user_agent,
        cache_dir=ctx.cache_dir,
    )
