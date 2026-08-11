"""DVI-003 acceptance criteria: audit-traceable evidence, data-driven queries."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from disruption_index.config import Company, FactorConfig, Universe
from disruption_index.ingest import run_ingest
from disruption_index.ingest.http import PoliteClient
from disruption_index.ingest.sec_fulltext import EFTS_URL, SecFullTextAdapter
from disruption_index.normalize.evidence import run_evidence, section_at, to_text

FIXTURES = Path(__file__).parent / "fixtures" / "sec"
UA = "DVI research bot (ops@example.com)"

UNIVERSE = Universe(
    companies=(Company(ticker="TTEC", name="Fixture CX", core_task="support interactions"),)
)


def factor(**evidence) -> FactorConfig:
    base = {
        "keywords": ["generative AI", "pricing pressure"],
        "forms": ["10-K", "10-Q"],
        "sections": ["risk_factors", "mdna", "human_capital", "business"],
        "snippet_context_chars": 400,
        "max_hits_per_company": 10,
        "fetch_documents": True,
    }
    base.update(evidence)
    return FactorConfig(
        name="ai_screen_work",
        thesis="t",
        falsified_if="f",
        sources=("sec_fulltext",),
        weights={"F": 0.25, "R": 0.3, "I": 0.3, "X": 0.15},
        evidence=base,
        observables=("headcount_reduction",),
    )


def load(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class FakeEdgar:
    def __init__(self, hits: bytes | None = None) -> None:
        self.calls: list[str] = []
        self._hits = hits if hits is not None else load("efts_hits.json")

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append(url)
        if "company_tickers" in url:
            return httpx.Response(200, content=load("company_tickers.json"))
        if "search-index" in url:
            return httpx.Response(200, content=self._hits)
        if url.endswith("fixture10q.htm"):
            return httpx.Response(
                200, content=load("fixture10q.htm"), headers={"content-type": "text/html"}
            )
        if url.endswith("fixture10k.htm"):
            return httpx.Response(404)  # a document we cannot read is normal
        return httpx.Response(404)

    def searches(self) -> list[str]:
        return [c for c in self.calls if "search-index" in c]


def make_adapter(edgar: FakeEdgar, fake_sleep, tick_clock, cfg: FactorConfig | None = None):
    sleep, _ = fake_sleep
    client = PoliteClient(
        UA,
        transport=httpx.MockTransport(edgar),
        sleep=sleep,
        clock=tick_clock,
        backoff=0.0,
        max_retries=0,
    )
    return SecFullTextAdapter(UNIVERSE, cfg or factor(), client=client)


@pytest.fixture
def edgar() -> FakeEdgar:
    return FakeEdgar()


def test_queries_come_from_the_factor_config_not_the_code(
    edgar, store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    cfg = factor(keywords=["labor arbitrage"], forms=["20-F"], fetch_documents=False)
    adapter = make_adapter(edgar, fake_sleep, tick_clock, cfg)

    run_ingest(adapter, store_factory("sec_fulltext"), cursors, now=frozen_now)

    (search,) = edgar.searches()
    assert "labor+arbitrage" in search or "labor%20arbitrage" in search
    assert "20-F" in search
    assert EFTS_URL in search


def test_hits_and_documents_are_stored_with_provenance(
    edgar, store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    store = store_factory("sec_fulltext")

    report = run_ingest(make_adapter(edgar, fake_sleep, tick_clock), store, cursors, now=frozen_now)

    kinds = [e.meta["kind"] for e in store.entries()]
    assert kinds.count("search_response") == 2  # one per keyword
    assert kinds.count("document") == 1  # the 10-K document 404s; the 10-Q lands
    assert report.failures == ()

    doc = next(e for e in store.entries() if e.meta["kind"] == "document")
    assert doc.meta["accession"] == "0001013880-25-000031"
    assert doc.source_uri.endswith("/1013880/000101388025000031/fixture10q.htm")
    assert doc.meta["form"] == "10-Q"


def test_cursor_tracks_the_newest_matching_filing(
    edgar, store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    run_ingest(
        make_adapter(edgar, fake_sleep, tick_clock),
        store_factory("sec_fulltext"),
        cursors,
        now=frozen_now,
    )

    assert cursors.load("sec_fulltext__0001013880").value == "2025-08-06|0001013880-25-000031"


def test_no_hits_stores_nothing(store_factory, cursors, frozen_now, fake_sleep, tick_clock) -> None:
    empty = json.dumps({"hits": {"total": {"value": 0}, "hits": []}}).encode()
    adapter = make_adapter(FakeEdgar(hits=empty), fake_sleep, tick_clock)

    report = run_ingest(adapter, store_factory("sec_fulltext"), cursors, now=frozen_now)

    assert report.written == 0
    assert report.failures == ()


def test_html_to_text_drops_markup_and_scripts() -> None:
    text = to_text(load("fixture10q.htm"))

    assert "<p>" not in text and "var x" not in text
    assert "customer support interactions" in text  # &nbsp; decoded


def test_section_labelling_uses_the_nearest_preceding_heading() -> None:
    text = to_text(load("fixture10q.htm"))

    assert section_at(text, text.index("Advances in artificial")) == "risk_factors"
    assert section_at(text, text.index("We employed approximately")) == "human_capital"
    assert section_at(text, text.index("Revenue declined")) == "mdna"


def test_evidence_corpus_is_citable_per_company(
    edgar, layout, store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    cfg = factor()
    run_ingest(
        make_adapter(edgar, fake_sleep, tick_clock, cfg),
        store_factory("sec_fulltext"),
        cursors,
        now=frozen_now,
    )

    evidence_path, coverage_path = run_evidence(cfg, layout)
    rows = [json.loads(line) for line in evidence_path.read_text().splitlines() if line]

    snippets = [r for r in rows if r["snippet"]]
    assert snippets, "expected at least one quoted passage"
    for row in snippets:
        assert row["accession"] and row["url"].startswith("https://www.sec.gov/")
        assert row["ticker"] == "TTEC"
        assert row["keyword"].lower() in row["snippet"].lower()
        assert row["snippet_source"] == "document"

    risk = next(r for r in snippets if r["section"] == "risk_factors")
    assert "human agent hours" in risk["snippet"]

    coverage = json.loads(coverage_path.read_text())
    assert coverage["companies"]["TTEC"]["snippets"] >= 1
    assert "risk_factors" in coverage["companies"]["TTEC"]["sections"]


def test_unfetched_hits_become_references_not_invented_snippets(
    edgar, layout, store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    """The 10-K document 404s — it must still be citable, with no snippet claimed."""
    cfg = factor()
    run_ingest(
        make_adapter(edgar, fake_sleep, tick_clock, cfg),
        store_factory("sec_fulltext"),
        cursors,
        now=frozen_now,
    )

    evidence_path, _ = run_evidence(cfg, layout)
    rows = [json.loads(line) for line in evidence_path.read_text().splitlines() if line]

    references = [r for r in rows if r["snippet"] is None]
    assert references
    assert {r["snippet_source"] for r in references} == {"search_hit_only"}
    assert all(r["accession"] == "0001013880-25-000009" for r in references)
    assert all("-index.htm" in r["url"] for r in references)


def test_fetch_documents_off_keeps_hit_lists_only(
    edgar, store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    cfg = factor(fetch_documents=False)
    store = store_factory("sec_fulltext")

    run_ingest(make_adapter(edgar, fake_sleep, tick_clock, cfg), store, cursors, now=frozen_now)

    assert {e.meta["kind"] for e in store.entries()} == {"search_response"}
