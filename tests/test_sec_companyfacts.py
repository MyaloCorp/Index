"""DVI-002 acceptance criteria. Fixture CIKs/values are illustrative, not real filings."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from disruption_index.config import Company, Universe
from disruption_index.ingest import run_ingest
from disruption_index.ingest.http import PoliteClient
from disruption_index.ingest.sec_companyfacts import SecCompanyFactsAdapter

FIXTURES = Path(__file__).parent / "fixtures" / "sec"
UA = "DVI research bot (ops@example.com)"

UNIVERSE = Universe(
    companies=(Company(ticker="TTEC", name="Fixture CX", core_task="support interactions"),)
)


def load(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class FakeEdgar:
    """Serves the three EDGAR endpoints from fixtures and counts what was asked for."""

    def __init__(self, submissions: bytes | None = None) -> None:
        self.calls: list[str] = []
        self._submissions = submissions or load("submissions_0001013880.json")

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append(url)
        if "company_tickers" in url:
            return httpx.Response(200, content=load("company_tickers.json"))
        if "/submissions/" in url:
            return httpx.Response(200, content=self._submissions)
        if "/companyfacts/" in url:
            return httpx.Response(200, content=load("companyfacts_0001013880.json"))
        return httpx.Response(404)

    @property
    def companyfacts_calls(self) -> int:
        return sum("/companyfacts/" in c for c in self.calls)


@pytest.fixture
def edgar() -> FakeEdgar:
    return FakeEdgar()


def make_adapter(edgar: FakeEdgar, fake_sleep, tick_clock) -> SecCompanyFactsAdapter:
    sleep, _ = fake_sleep
    client = PoliteClient(
        UA, transport=httpx.MockTransport(edgar), sleep=sleep, clock=tick_clock, backoff=0.0
    )
    return SecCompanyFactsAdapter(UNIVERSE, client=client)


def test_ciks_come_from_secs_own_mapping(edgar, fake_sleep, tick_clock) -> None:
    adapter = make_adapter(edgar, fake_sleep, tick_clock)
    assert adapter.partitions() == ["0001013880"]


def test_fundamentals_land_stamped_with_accession_and_period(
    edgar, store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    adapter = make_adapter(edgar, fake_sleep, tick_clock)
    store = store_factory("sec_companyfacts")

    report = run_ingest(adapter, store, cursors, now=frozen_now)

    # Two records per company: the submissions document (SIC + filing history, which
    # DVI-007 resolves industry from) and the company-facts document itself.
    assert report.written == 2
    entry = next(e for e in store.entries() if e.meta["kind"] == "companyfacts")
    assert entry.record_id == "CIK0001013880"
    assert entry.meta["accession"] == "0001013880-25-000031"  # provenance (§10)
    assert entry.meta["filed"] == "2025-08-06"
    assert entry.meta["report_date"] == "2025-06-30"
    assert entry.meta["ticker"] == "TTEC"
    assert entry.source_uri.endswith("/companyfacts/CIK0001013880.json")
    assert json.loads(store.read(entry.digest))["cik"] == 1013880


def test_cursor_ignores_non_periodic_filings(
    edgar, store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    """The newest filing is an 8-K; the cursor must track the newest 10-Q."""
    adapter = make_adapter(edgar, fake_sleep, tick_clock)
    run_ingest(adapter, store_factory("sec_companyfacts"), cursors, now=frozen_now)

    assert cursors.load("sec_companyfacts__0001013880").value == "2025-08-06|0001013880-25-000031"


def test_incremental_pull_skips_the_large_document(
    edgar, store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    store = store_factory("sec_companyfacts")
    run_ingest(make_adapter(edgar, fake_sleep, tick_clock), store, cursors, now=frozen_now)
    assert edgar.companyfacts_calls == 1

    second = run_ingest(make_adapter(edgar, fake_sleep, tick_clock), store, cursors, now=frozen_now)

    assert second.written == 0
    assert second.fetched == 0
    # The whole point: unchanged company => submissions checked, company-facts not re-pulled.
    assert edgar.companyfacts_calls == 1


def test_new_filing_advances_the_cursor_and_refetches(
    store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    store = store_factory("sec_companyfacts")
    run_ingest(make_adapter(FakeEdgar(), fake_sleep, tick_clock), store, cursors, now=frozen_now)

    newer = json.loads(load("submissions_0001013880.json"))
    recent = newer["filings"]["recent"]
    recent["accessionNumber"].insert(0, "0001013880-25-000044")
    recent["filingDate"].insert(0, "2025-11-05")
    recent["reportDate"].insert(0, "2025-09-30")
    recent["form"].insert(0, "10-Q")
    recent["primaryDocument"].insert(0, "e.htm")
    edgar = FakeEdgar(submissions=json.dumps(newer).encode())

    report = run_ingest(make_adapter(edgar, fake_sleep, tick_clock), store, cursors, now=frozen_now)

    assert report.fetched == 2
    assert edgar.companyfacts_calls == 1
    key = "sec_companyfacts__0001013880"
    assert cursors.load(key).value == "2025-11-05|0001013880-25-000044"
    # The submissions document changed (it now lists the new filing) so it is stored
    # again; company-facts came back byte-identical and was deduplicated.
    assert (report.written, report.deduplicated) == (1, 1)
    assert len({e.digest for e in store.entries()}) == 3


def test_each_company_keeps_its_own_cursor(
    store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    """A busy filer must not push a quiet filer's cursor past its unseen filings."""
    universe = Universe(
        companies=(
            Company(ticker="TTEC", name="Fixture CX", core_task="support"),
            Company(ticker="TASK", name="Fixture Digital", core_task="moderation"),
        )
    )
    sleep, _ = fake_sleep
    edgar = FakeEdgar()
    adapter = SecCompanyFactsAdapter(
        universe,
        client=PoliteClient(
            UA, transport=httpx.MockTransport(edgar), sleep=sleep, clock=tick_clock, backoff=0.0
        ),
    )

    report = run_ingest(adapter, store_factory("sec_companyfacts"), cursors, now=frozen_now)

    assert report.partitions == 2
    assert cursors.path("sec_companyfacts__0001013880").exists()
    assert cursors.path("sec_companyfacts__0001829864").exists()


def test_a_broken_partition_does_not_lose_the_others(
    store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    universe = Universe(
        companies=(
            Company(ticker="TTEC", name="Fixture CX", core_task="support"),
            Company(ticker="TASK", name="Fixture Digital", core_task="moderation"),
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "company_tickers" in url:
            return httpx.Response(200, content=load("company_tickers.json"))
        if "CIK0001829864" in url:
            return httpx.Response(404)  # delisted / no filings
        if "/submissions/" in url:
            return httpx.Response(200, content=load("submissions_0001013880.json"))
        return httpx.Response(200, content=load("companyfacts_0001013880.json"))

    sleep, _ = fake_sleep
    adapter = SecCompanyFactsAdapter(
        universe,
        client=PoliteClient(
            UA,
            transport=httpx.MockTransport(handler),
            sleep=sleep,
            clock=tick_clock,
            backoff=0.0,
            max_retries=0,
        ),
    )

    report = run_ingest(adapter, store_factory("sec_companyfacts"), cursors, now=frozen_now)

    assert report.written == 2  # submissions + company-facts for the healthy CIK
    assert report.failures == ("0001829864",)


def test_company_with_no_periodic_filings_is_skipped_not_crashed(
    store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    empty = json.dumps(
        {
            "filings": {
                "recent": {"form": ["8-K"], "accessionNumber": ["x"], "filingDate": ["2025-01-01"]}
            }
        }
    )
    adapter = make_adapter(FakeEdgar(submissions=empty.encode()), fake_sleep, tick_clock)

    report = run_ingest(adapter, store_factory("sec_companyfacts"), cursors, now=frozen_now)

    assert report.written == 0
    assert report.failures == ()
