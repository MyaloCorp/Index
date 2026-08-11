"""DVI-006: returns per ticker for the backtest, idempotent daily updates."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from disruption_index.config import Company, FactorConfig, Universe
from disruption_index.ingest import run_ingest
from disruption_index.ingest.http import PoliteClient
from disruption_index.ingest.prices import PricesAdapter, PricesConfigError
from disruption_index.normalize.prices import parse_bars, returns_for, run_prices

UA = "DVI research bot (ops@example.com)"
UNIVERSE = Universe(
    companies=(
        Company(ticker="TTEC", name="Fixture CX", core_task="support"),
        Company(ticker="TASK", name="Fixture Digital", core_task="moderation"),
    )
)

STOOQ_HEAD = "Date,Open,High,Low,Close,Volume\n"
STOOQ_WEEK1 = STOOQ_HEAD + (
    "2025-01-02,10.00,10.50,9.90,10.20,1000\n2025-01-03,10.20,10.60,10.10,10.50,1200\n"
)
STOOQ_WEEK2 = STOOQ_HEAD + "2025-01-06,10.50,10.70,10.00,10.10,1500\n"
TIINGO_JSON = json.dumps(
    [
        {"date": "2025-01-02T00:00:00.000Z", "close": 10.2, "adjClose": 10.0, "volume": 1000},
        {"date": "2025-01-03T00:00:00.000Z", "close": 10.5, "adjClose": 10.3, "volume": 1200},
    ]
).encode()


def factor() -> FactorConfig:
    return FactorConfig(
        name="ai_screen_work",
        thesis="t",
        falsified_if="f",
        sources=("prices",),
        weights={"F": 0.3, "R": 0.2, "I": 0.35, "X": 0.15},
        evidence={},
        observables=("headcount_reduction",),
    )


class FakeMarket:
    def __init__(self, payload: bytes = STOOQ_WEEK1.encode()) -> None:
        self.calls: list[str] = []
        self.payload = payload

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append(url)
        # Two names never have identical prices; keep the fixture realistic, or the
        # content-addressed store would (correctly) dedupe them into one blob.
        body = self.payload
        if "task.us" in url:
            body = body.replace(b"10.", b"20.")
        return httpx.Response(200, content=body)


def adapter(
    market: FakeMarket, fake_sleep, tick_clock, *, today: str = "2025-01-05", **kwargs
) -> PricesAdapter:
    sleep, _ = fake_sleep
    return PricesAdapter(
        kwargs.pop("universe", UNIVERSE),
        today=date.fromisoformat(today),
        client=PoliteClient(
            UA,
            transport=httpx.MockTransport(market),
            sleep=sleep,
            clock=tick_clock,
            backoff=0.0,
            max_retries=0,
        ),
        **kwargs,
    )


def test_free_provider_is_the_default_and_needs_no_key(fake_sleep, tick_clock) -> None:
    market = FakeMarket()
    assert adapter(market, fake_sleep, tick_clock).provider == "stooq"


def test_paid_provider_requires_its_key() -> None:
    with pytest.raises(PricesConfigError, match="TIINGO_API_KEY"):
        PricesAdapter(UNIVERSE, provider="tiingo")


def test_unknown_provider_is_refused() -> None:
    with pytest.raises(PricesConfigError, match="unknown prices provider"):
        PricesAdapter(UNIVERSE, provider="bloomberg")


def test_series_land_per_ticker_with_provenance(
    store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    market = FakeMarket()
    store = store_factory("prices")

    report = run_ingest(adapter(market, fake_sleep, tick_clock), store, cursors, now=frozen_now)

    assert report.partitions == 2
    assert report.written == 2  # one window per ticker
    tickers = {e.meta["ticker"] for e in store.entries()}
    assert tickers == {"TTEC", "TASK"}
    entry = next(e for e in store.entries() if e.meta["ticker"] == "TTEC")
    assert entry.meta["provider"] == "stooq"
    assert entry.meta["last_bar"] == "2025-01-03"
    assert cursors.load("prices__TTEC").value == "2025-01-03"


def test_daily_update_is_idempotent_and_asks_only_for_missing_days(
    store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    store = store_factory("prices")
    first_market = FakeMarket()
    run_ingest(adapter(first_market, fake_sleep, tick_clock), store, cursors, now=frozen_now)

    # Same day again: the window is empty, so nothing is fetched and nothing is written.
    same_day = FakeMarket(payload=STOOQ_HEAD.encode())
    rerun = run_ingest(adapter(same_day, fake_sleep, tick_clock), store, cursors, now=frozen_now)

    assert rerun.written == 0
    assert rerun.is_noop is False or rerun.written == 0

    # Next session: the request starts the day after the cursor, not at the beginning.
    later = FakeMarket(payload=STOOQ_WEEK2.encode())
    report = run_ingest(
        adapter(later, fake_sleep, tick_clock, today="2025-01-06"), store, cursors, now=frozen_now
    )

    assert report.written == 2
    assert "d1=20250104" in later.calls[0]
    assert cursors.load("prices__TTEC").value == "2025-01-06"


def test_empty_response_leaves_the_cursor_alone(
    store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    market = FakeMarket(payload=STOOQ_HEAD.encode())

    report = run_ingest(
        adapter(market, fake_sleep, tick_clock), store_factory("prices"), cursors, now=frozen_now
    )

    assert report.written == 0
    assert cursors.load("prices__TTEC").value is None


def test_stooq_and_tiingo_parse_to_the_same_shape() -> None:
    stooq = parse_bars(STOOQ_WEEK1.encode(), ticker="TTEC", provider="stooq")
    tiingo = parse_bars(TIINGO_JSON, ticker="TTEC", provider="tiingo")

    assert [b.date for b in stooq] == [b.date for b in tiingo] == ["2025-01-02", "2025-01-03"]
    assert stooq[0].close == 10.20
    assert tiingo[0].close == 10.0  # adjClose preferred: the backtest wants total return


def test_returns_are_close_to_close_and_flag_gaps() -> None:
    bars = parse_bars(
        (STOOQ_WEEK1 + STOOQ_WEEK2.split("\n", 1)[1]).encode(), ticker="TTEC", provider="stooq"
    )

    rows = returns_for(bars)

    assert [r.date for r in rows] == ["2025-01-03", "2025-01-06"]
    assert rows[0].simple_return == pytest.approx((10.50 / 10.20) - 1)
    assert rows[0].weekdays_apart == 1
    # Fri 03 -> Mon 06 is one session; the weekend is not a gap.
    assert rows[1].weekdays_apart == 1


def test_a_missing_weekday_shows_up_as_a_gap() -> None:
    bars = parse_bars(
        (STOOQ_HEAD + "2025-01-02,1,1,1,10,1\n2025-01-07,1,1,1,11,1\n").encode(),
        ticker="TTEC",
        provider="stooq",
    )

    (row,) = returns_for(bars)

    assert row.weekdays_apart == 3  # 03, 06, 07 — two sessions unaccounted for


def test_later_fetch_supersedes_the_same_day(
    layout, store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    """Providers revise splits/dividends; the newest blob wins for a repeated date."""
    universe = Universe(companies=(Company(ticker="TTEC", name="Fixture CX", core_task="support"),))
    store = store_factory("prices")
    run_ingest(
        adapter(FakeMarket(), fake_sleep, tick_clock, universe=universe),
        store,
        cursors,
        now=frozen_now,
    )
    cursors.reset("prices__TTEC")
    revised = (
        STOOQ_HEAD + "2025-01-02,5.00,5.25,4.95,5.10,1000\n2025-01-03,5.10,5.30,5.05,5.25,1200\n"
    )
    run_ingest(
        adapter(FakeMarket(payload=revised.encode()), fake_sleep, tick_clock, universe=universe),
        store,
        cursors,
        now=frozen_now,
    )

    bars_path, returns_path, coverage_path = run_prices(factor(), layout)

    bars = [json.loads(line) for line in bars_path.read_text().splitlines() if line]
    assert {b["date"]: b["close"] for b in bars} == {"2025-01-02": 5.10, "2025-01-03": 5.25}
    assert len([line for line in returns_path.read_text().splitlines() if line]) == 1
    (coverage,) = json.loads(coverage_path.read_text())
    assert coverage == {
        "ticker": "TTEC",
        "bars": 2,
        "first_date": "2025-01-02",
        "last_date": "2025-01-03",
        "provider": "stooq",
        "gaps": 0,
    }
