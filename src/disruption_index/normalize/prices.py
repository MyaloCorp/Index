"""Daily bars → returns series (DVI-006), the backtest's input.

Stored payloads are overlapping windows fetched on different days, so the same trading
day can appear in several blobs. Bars are keyed on (ticker, date) with the most recently
fetched blob winning — providers do revise splits and dividends, and the later fetch is
the corrected one.

Returns are simple close-to-close over *consecutive stored bars*. Each return records the
prior bar's date, so a gap (halt, missing window, delisting) is visible in the row rather
than being smoothed into a multi-day return that looks like a one-day move.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from disruption_index.config import FactorConfig
from disruption_index.ingest.store import RawStore
from disruption_index.paths import DataLayout

log = logging.getLogger(__name__)

SOURCE = "prices"


@dataclass(frozen=True, slots=True)
class Bar:
    ticker: str
    date: str
    close: float
    open: float | None = None
    high: float | None = None
    low: float | None = None
    volume: float | None = None
    provider: str = ""


@dataclass(frozen=True, slots=True)
class Return:
    ticker: str
    date: str
    prev_date: str
    weekdays_apart: int
    """1 for a normal session. >1 means weekdays are missing between the two closes —
    a holiday, a halt, or a window we never fetched. Reported, never interpolated."""
    close: float
    prev_close: float
    simple_return: float


@dataclass(frozen=True, slots=True)
class SeriesCoverage:
    ticker: str
    bars: int
    first_date: str
    last_date: str
    provider: str
    gaps: int
    """Return steps spanning more than one weekday (holiday, halt, or unfetched window)."""


def parse_bars(content: bytes, *, ticker: str, provider: str) -> list[Bar]:
    text = content.decode("utf-8", errors="replace").strip()
    if not text:
        return []
    if provider == "stooq":
        return _parse_stooq(text, ticker)
    return _parse_tiingo(text, ticker)


def _parse_stooq(text: str, ticker: str) -> list[Bar]:
    bars: list[Bar] = []
    for row in csv.DictReader(io.StringIO(text)):
        day = (row.get("Date") or "").strip()
        close = _number(row.get("Close"))
        if not day or close is None:
            continue
        bars.append(
            Bar(
                ticker=ticker,
                date=day,
                close=close,
                open=_number(row.get("Open")),
                high=_number(row.get("High")),
                low=_number(row.get("Low")),
                volume=_number(row.get("Volume")),
                provider="stooq",
            )
        )
    return bars


def _parse_tiingo(text: str, ticker: str) -> list[Bar]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        log.warning("%s[%s]: unparseable tiingo payload", SOURCE, ticker)
        return []
    bars: list[Bar] = []
    for row in payload if isinstance(payload, list) else []:
        day = str(row.get("date", ""))[:10]
        # adjClose when present: the backtest compares total-return-like series.
        close = _number(row.get("adjClose")) or _number(row.get("close"))
        if not day or close is None:
            continue
        bars.append(
            Bar(
                ticker=ticker,
                date=day,
                close=close,
                open=_number(row.get("adjOpen")) or _number(row.get("open")),
                high=_number(row.get("adjHigh")) or _number(row.get("high")),
                low=_number(row.get("adjLow")) or _number(row.get("low")),
                volume=_number(row.get("adjVolume")) or _number(row.get("volume")),
                provider="tiingo",
            )
        )
    return bars


def returns_for(bars: list[Bar]) -> list[Return]:
    ordered = sorted(bars, key=lambda b: b.date)
    out: list[Return] = []
    for previous, current in zip(ordered, ordered[1:], strict=False):
        if previous.close == 0:
            continue
        out.append(
            Return(
                ticker=current.ticker,
                date=current.date,
                prev_date=previous.date,
                weekdays_apart=_weekdays_between(previous.date, current.date),
                close=current.close,
                prev_close=previous.close,
                simple_return=round(current.close / previous.close - 1.0, 8),
            )
        )
    return out


def run_prices(factor: FactorConfig, layout: DataLayout) -> tuple[Path, Path, Path]:
    store = RawStore(layout.raw, SOURCE)
    by_ticker: dict[str, dict[str, Bar]] = {}
    providers: dict[str, str] = {}

    for entry in sorted(store.entries(), key=lambda e: e.fetched_at):
        ticker = str(entry.meta.get("ticker", ""))
        provider = str(entry.meta.get("provider", "stooq"))
        providers[ticker] = provider
        try:
            content = store.read(entry.digest)
        except OSError:
            log.exception("%s: unreadable blob %s", SOURCE, entry.digest)
            continue
        for bar in parse_bars(content, ticker=ticker, provider=provider):
            # Later fetch wins for the same day: providers revise splits and dividends.
            by_ticker.setdefault(ticker, {})[bar.date] = bar

    out_dir = layout.interim / factor.name
    out_dir.mkdir(parents=True, exist_ok=True)
    bars_path, returns_path = out_dir / "prices.jsonl", out_dir / "returns.jsonl"
    coverage_path = out_dir / "prices_coverage.json"

    coverage: list[dict[str, Any]] = []
    with (
        bars_path.open("w", encoding="utf-8", newline="\n") as bars_fh,
        returns_path.open("w", encoding="utf-8", newline="\n") as returns_fh,
    ):
        for ticker, days in sorted(by_ticker.items()):
            bars = sorted(days.values(), key=lambda b: b.date)
            if not bars:
                continue
            for bar in bars:
                bars_fh.write(json.dumps(asdict(bar), sort_keys=True, separators=(",", ":")) + "\n")
            rows = returns_for(bars)
            for row in rows:
                returns_fh.write(
                    json.dumps(asdict(row), sort_keys=True, separators=(",", ":")) + "\n"
                )
            coverage.append(
                asdict(
                    SeriesCoverage(
                        ticker=ticker,
                        bars=len(bars),
                        first_date=bars[0].date,
                        last_date=bars[-1].date,
                        provider=providers.get(ticker, ""),
                        gaps=sum(1 for r in rows if r.weekdays_apart > 1),
                    )
                )
            )

    coverage_path.write_text(
        json.dumps(coverage, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return bars_path, returns_path, coverage_path


def _weekdays_between(start: str, end: str) -> int:
    """Weekday steps from `start` to `end`. A proxy for trading days: we deliberately do
    not carry an exchange holiday calendar, so a market holiday shows up as a gap of 2."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    days = 0
    cursor = first
    while cursor < last:
        cursor += timedelta(days=1)
        if cursor.weekday() < 5:
            days += 1
    return max(days, 1)


def _number(raw: Any) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "")
    if not text or text in {"N/A", "null", "-"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None
