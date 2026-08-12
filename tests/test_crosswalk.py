"""DVI-007: deterministic, auditable entity resolution with nothing dropped."""

from __future__ import annotations

import json
from pathlib import Path

from disruption_index.config import Company, FactorConfig, Universe
from disruption_index.ingest import RawRecord, RawStore
from disruption_index.normalize.crosswalk import load_sic, resolve, run_crosswalk

from .conftest import FIXED_NOW

SUBMISSIONS = json.dumps(
    {
        "cik": "1013880",
        "name": "FIXTURE CX HOLDINGS, INC.",
        "sic": "7389",
        "sicDescription": "Services-Computer Programming",
        "filings": {"recent": {"form": ["10-Q"]}},
    }
).encode()

MIX = [
    {"industry_code": "561400", "occupation_code": "43-4051", "weight": 0.625, "version": "2024"},
    {"industry_code": "561400", "occupation_code": "43-3031", "weight": 0.25, "version": "2024"},
    {"industry_code": "561400", "occupation_code": "11-1021", "weight": 0.125, "version": "2024"},
]


def universe(**overrides) -> Universe:
    company = Company(
        ticker="TTEC",
        name="Fixture CX",
        core_task="support interactions",
        **overrides,
    )
    return Universe(companies=(company,))


def factor(**raw) -> FactorConfig:
    return FactorConfig(
        name="ai_screen_work",
        thesis="t",
        falsified_if="f",
        sources=("sec_companyfacts",),
        weights={"F": 0.3, "R": 0.2, "I": 0.35, "X": 0.15},
        evidence={},
        observables=("headcount_reduction",),
        raw={"crosswalks": raw},
    )


def seed_submissions(layout) -> RawStore:
    store = RawStore(layout.raw, "sec_companyfacts")
    store.write(
        RawRecord(
            record_id="CIK0001013880|submissions",
            cursor="2025-08-06|0001013880-25-000031",
            content=SUBMISSIONS,
            source_uri="https://data.sec.gov/submissions/CIK0001013880.json",
            meta={
                "cik": "0001013880",
                "ticker": "TTEC",
                "accession": "0001013880-25-000031",
                "kind": "submissions",
            },
        ),
        fetched_at=FIXED_NOW,
    )
    return store


def test_sic_is_read_from_the_stored_submissions_document(layout) -> None:
    store = seed_submissions(layout)

    resolved = load_sic(store)

    assert resolved["0001013880"]["sic"] == "7389"
    assert resolved["0001013880"]["accession"] == "0001013880-25-000031"


def test_industry_tier_resolves_and_records_every_hop() -> None:
    entities, occupations, unmatched = resolve(
        universe(naics="561400"),
        sic_by_cik={"0001013880": {"sic": "7389", "accession": "0001013880-25-000031"}},
        ticker_to_cik={"TTEC": "0001013880"},
        sic_to_naics={},
        industry_mix=MIX,
        overrides={},
        oes_version="2024",
    )

    (entity,) = entities
    assert (entity.cik, entity.sic, entity.naics) == ("0001013880", "7389", "561400")
    assert entity.fidelity == "industry"
    assert entity.provenance["naics"] == "universe.yaml"
    assert entity.provenance["sic"] == "sec_submissions:0001013880-25-000031"
    assert entity.provenance["occupation_mix"] == "bls_oes@2024:naics:561400"
    assert unmatched == []

    assert {o.occupation_key for o in occupations} == {"soc:43-4051", "soc:43-3031", "soc:11-1021"}
    assert all(o.fidelity == "industry" for o in occupations)


def test_sic_naics_table_is_used_when_the_universe_does_not_declare_one() -> None:
    entities, _, _ = resolve(
        universe(),
        sic_by_cik={"0001013880": {"sic": "7389", "accession": "a"}},
        ticker_to_cik={"TTEC": "0001013880"},
        sic_to_naics={"7389": "561400"},
        industry_mix=MIX,
        overrides={},
    )

    (entity,) = entities
    assert entity.naics == "561400"
    assert entity.provenance["naics"] == "sic_naics_table"


def test_disclosed_workforce_mix_outranks_the_industry_default() -> None:
    """A firm's own human-capital disclosure describes *this* firm, not its SIC neighbours."""
    _, occupations, _ = resolve(
        universe(naics="561400"),
        sic_by_cik={"0001013880": {"sic": "7389", "accession": "a"}},
        ticker_to_cik={"TTEC": "0001013880"},
        sic_to_naics={},
        industry_mix=MIX,
        overrides={"TTEC": {"workforce": {"43-4051": 90, "11-1021": 10}}},
    )

    assert {o.fidelity for o in occupations} == {"workforce"}
    weights = {o.occupation_key: o.weight for o in occupations}
    assert weights == {"soc:43-4051": 0.9, "soc:11-1021": 0.1}  # renormalised to 1


def test_segment_mix_outranks_workforce() -> None:
    _, occupations, _ = resolve(
        universe(naics="561400"),
        sic_by_cik={},
        ticker_to_cik={"TTEC": "0001013880"},
        sic_to_naics={},
        industry_mix=MIX,
        overrides={
            "TTEC": {
                "workforce": {"43-4051": 1},
                "segment": {"43-4051": 3, "43-3031": 1},
            }
        },
    )

    assert {o.fidelity for o in occupations} == {"segment"}
    assert {o.occupation_key: o.weight for o in occupations} == {
        "soc:43-4051": 0.75,
        "soc:43-3031": 0.25,
    }


def test_unresolvable_company_is_surfaced_not_dropped() -> None:
    entities, occupations, unmatched = resolve(
        universe(),
        sic_by_cik={},
        ticker_to_cik={},
        sic_to_naics={},
        industry_mix=MIX,
        overrides={},
    )

    (entity,) = entities  # still present in the entity table
    assert entity.fidelity is None
    assert set(entity.issues) == {"no_cik", "no_sic", "no_naics", "no_occupation_mix"}
    assert occupations == []
    assert unmatched[0]["ticker"] == "TTEC"
    assert unmatched[0]["issues"] == list(entity.issues)


def test_naics_is_never_inferred_from_a_name() -> None:
    """No SIC mapping and no declared code means unmatched — not a plausible guess."""
    entities, _, unmatched = resolve(
        universe(),
        sic_by_cik={"0001013880": {"sic": "7389", "accession": "a"}},
        ticker_to_cik={"TTEC": "0001013880"},
        sic_to_naics={},  # operator has not supplied a concordance
        industry_mix=MIX,
        overrides={},
    )

    assert entities[0].naics is None
    assert "no_naics" in unmatched[0]["issues"]


def test_occupation_codes_are_canonicalised_for_the_join() -> None:
    _, occupations, _ = resolve(
        universe(naics="561400"),
        sic_by_cik={},
        ticker_to_cik={},
        sic_to_naics={},
        industry_mix=[
            {"industry_code": "561400", "occupation_code": "43-4051.00", "weight": 1.0},
        ],
        overrides={},
    )

    assert occupations[0].occupation_key == "soc:43-4051"


def test_run_crosswalk_writes_reproducible_tables(layout, tmp_path: Path) -> None:
    seed_submissions(layout)
    interim = layout.interim / "ai_screen_work"
    interim.mkdir(parents=True, exist_ok=True)
    (interim / "industry_mix.jsonl").write_text(
        "\n".join(json.dumps(row) for row in MIX) + "\n", encoding="utf-8"
    )
    table = tmp_path / "sic_naics.csv"
    table.write_text("sic,naics\n7389,561400\n", encoding="utf-8")
    cfg = factor(sic_naics=str(table))

    entities_path, occupations_path, unmatched_path = run_crosswalk(
        cfg, universe(), layout, tmp_path
    )
    first = entities_path.read_bytes(), occupations_path.read_bytes()

    run_crosswalk(cfg, universe(), layout, tmp_path)

    assert (entities_path.read_bytes(), occupations_path.read_bytes()) == first  # deterministic
    (entity,) = [json.loads(line) for line in entities_path.read_text().splitlines() if line]
    assert entity["fidelity"] == "industry"
    assert entity["naics"] == "561400"
    assert json.loads(unmatched_path.read_text()) == []
