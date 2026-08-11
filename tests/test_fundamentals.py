"""DVI-002: XBRL extraction degrades gracefully and keeps provenance."""

from __future__ import annotations

import json
from pathlib import Path

from disruption_index.config import load_factor
from disruption_index.ingest import RawRecord, RawStore
from disruption_index.normalize.fundamentals import extract, run_fundamentals

from .conftest import FIXED_NOW

FIXTURES = Path(__file__).parent / "fixtures" / "sec"
REPO_CONFIG = Path(__file__).resolve().parents[1] / "config"
DOCUMENT = json.loads((FIXTURES / "companyfacts_0001013880.json").read_text(encoding="utf-8"))


def test_extracts_facts_with_accession_and_period() -> None:
    facts, _ = extract(DOCUMENT, cik="0001013880", ticker="TTEC")

    revenue = [f for f in facts if f.metric == "revenue" and f.end == "2024-12-31"]
    assert len(revenue) == 1
    fact = revenue[0]
    assert fact.value == 2_300_000_000
    assert (fact.start, fact.end) == ("2024-01-01", "2024-12-31")
    assert fact.accession == "0001013880-25-000009"
    assert fact.form == "10-K"
    assert fact.unit == "USD"


def test_restatement_keeps_the_later_filing() -> None:
    """Two filings report FY2024 revenue; the one filed later supersedes."""
    facts, _ = extract(DOCUMENT, ticker="TTEC")

    fy24 = [f for f in facts if f.metric == "revenue" and f.end == "2024-12-31"]
    assert [f.value for f in fy24] == [2_300_000_000]
    assert fy24[0].filed == "2025-02-27"


def test_non_periodic_forms_are_ignored() -> None:
    facts, _ = extract(DOCUMENT, ticker="TTEC")
    assert all(f.form in {"10-K", "10-Q", "20-F", "40-F"} for f in facts)
    assert 999_000_000 not in [f.value for f in facts]  # the 8-K figure


def test_missing_tags_are_reported_not_crashed() -> None:
    facts, coverage = extract(DOCUMENT, ticker="TTEC")

    assert "gross_profit" in coverage.missing
    assert "cost_of_revenue" in coverage.missing
    assert coverage.found["revenue"] == "us-gaap:Revenues"  # which tag actually paid out
    assert facts  # the metrics that do exist still land


def test_renamed_revenue_tag_falls_back_in_order() -> None:
    renamed = json.loads(json.dumps(DOCUMENT))
    us_gaap = renamed["facts"]["us-gaap"]
    us_gaap["RevenueFromContractWithCustomerExcludingAssessedTax"] = us_gaap.pop("Revenues")

    _, coverage = extract(renamed, ticker="TTEC")

    assert coverage.found["revenue"].endswith("RevenueFromContractWithCustomerExcludingAssessedTax")


def test_empty_document_yields_no_facts_and_full_missing_list() -> None:
    facts, coverage = extract({"facts": {}}, ticker="ZZZZ")

    assert facts == []
    assert "revenue" in coverage.missing
    assert coverage.facts == 0


def test_run_fundamentals_writes_facts_and_coverage(layout, tmp_path: Path) -> None:
    store = RawStore(layout.raw, "sec_companyfacts")
    store.write(
        RawRecord(
            record_id="CIK0001013880",
            cursor="2025-08-06|0001013880-25-000031",
            content=(FIXTURES / "companyfacts_0001013880.json").read_bytes(),
            source_uri="https://data.sec.gov/api/xbrl/companyfacts/CIK0001013880.json",
            meta={"cik": "0001013880", "ticker": "TTEC", "accession": "0001013880-25-000031"},
        ),
        fetched_at=FIXED_NOW,
    )
    factor = load_factor("ai_screen_work", REPO_CONFIG)

    facts_path, coverage_path = run_fundamentals(factor, layout)

    rows = [json.loads(line) for line in facts_path.read_text().splitlines() if line]
    assert rows and all(row["ticker"] == "TTEC" for row in rows)

    (coverage,) = json.loads(coverage_path.read_text())
    assert coverage["ticker"] == "TTEC"
    assert coverage["source_accession"] == "0001013880-25-000031"
    assert coverage["missing"]  # gaps are published, not hidden
    assert "segment" in coverage["segments"]  # company-facts has none; DVI-010 must know
