"""DVI-004: pinned AI occupational-exposure dataset releases."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from disruption_index.config import FactorConfig
from disruption_index.ingest import run_ingest
from disruption_index.ingest.ai_exposure import AiExposureAdapter, releases_from
from disruption_index.ingest.dataset import DatasetConfigError, DatasetRelease
from disruption_index.ingest.http import PoliteClient
from disruption_index.normalize.exposure import parse as parse_exposure
from disruption_index.normalize.exposure import run_exposure
from disruption_index.normalize.occupations import canonical

FIXTURES = Path(__file__).parent / "fixtures" / "datasets"
UA = "DVI research bot (ops@example.com)"
AIOE_CSV = (FIXTURES / "aioe_sample.csv").read_bytes()


def factor(exposure: dict) -> FactorConfig:
    return FactorConfig(
        name="ai_screen_work",
        thesis="t",
        falsified_if="f",
        sources=("ai_exposure",),
        weights={"F": 0.25, "R": 0.3, "I": 0.3, "X": 0.15},
        evidence={},
        observables=("headcount_reduction",),
        exposure=exposure,
    )


def client(handler, fake_sleep, tick_clock) -> PoliteClient:
    sleep, _ = fake_sleep
    return PoliteClient(
        UA,
        transport=httpx.MockTransport(handler),
        sleep=sleep,
        clock=tick_clock,
        backoff=0.0,
        max_retries=0,
    )


# --------------------------------------------------------------------- DVI-004 ingest


def test_unpinned_release_is_refused(store_factory, cursors, frozen_now) -> None:
    adapter = AiExposureAdapter([DatasetRelease(name="aioe", url="https://example.org/a.csv")])

    report = run_ingest(adapter, store_factory("ai_exposure"), cursors, now=frozen_now)

    assert report.failures == ("aioe",)  # loud, and the other releases still run
    assert report.written == 0


def test_release_without_url_or_path_is_refused() -> None:
    with pytest.raises(DatasetConfigError, match="url"):
        DatasetRelease(name="aioe", version="2021.1").validate()


def test_pinned_release_is_fetched_once_then_skipped(
    store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(
            200, content=AIOE_CSV, headers={"last-modified": "Wed, 01 Jan 2025 00:00:00 GMT"}
        )

    release = DatasetRelease(name="aioe", version="2021.1", url="https://example.org/aioe.csv")
    store = store_factory("ai_exposure")

    first = run_ingest(
        AiExposureAdapter([release], client=client(handler, fake_sleep, tick_clock)),
        store,
        cursors,
        now=frozen_now,
    )
    second = run_ingest(
        AiExposureAdapter([release], client=client(handler, fake_sleep, tick_clock)),
        store,
        cursors,
        now=frozen_now,
    )

    assert first.written == 1
    assert second.written == 0 and second.fetched == 0
    assert len(calls) == 1  # the pin is the contract: no re-download
    (entry,) = list(store.entries())
    assert entry.record_id == "aioe@2021.1"
    assert entry.meta["dataset"] == "aioe"
    assert entry.content_type == "text/csv"


def test_bumping_the_version_refetches(
    store_factory, cursors, frozen_now, fake_sleep, tick_clock
) -> None:
    store = store_factory("ai_exposure")
    handler = lambda r: httpx.Response(200, content=AIOE_CSV)  # noqa: E731
    run_ingest(
        AiExposureAdapter(
            [DatasetRelease(name="aioe", version="2021.1", url="https://example.org/a.csv")],
            client=client(handler, fake_sleep, tick_clock),
        ),
        store,
        cursors,
        now=frozen_now,
    )

    report = run_ingest(
        AiExposureAdapter(
            [DatasetRelease(name="aioe", version="2023.2", url="https://example.org/a.csv")],
            client=client(handler, fake_sleep, tick_clock),
        ),
        store,
        cursors,
        now=frozen_now,
    )

    assert report.fetched == 1
    # Same bytes under a new pin: a new manifest entry, still one blob.
    assert {e.record_id for e in store.entries()} == {"aioe@2021.1", "aioe@2023.2"}
    assert len({e.digest for e in store.entries()}) == 1


def test_vendored_path_release_needs_no_network(
    store_factory, cursors, frozen_now, tmp_path: Path
) -> None:
    local = tmp_path / "aioe.csv"
    local.write_bytes(AIOE_CSV)
    adapter = AiExposureAdapter([DatasetRelease(name="aioe", version="2021.1", path=str(local))])

    report = run_ingest(adapter, store_factory("ai_exposure"), cursors, now=frozen_now)

    assert report.written == 1
    (entry,) = list(store_factory("ai_exposure").entries())
    assert entry.source_uri.startswith("file:")


def test_releases_come_from_the_factor_config() -> None:
    cfg = factor({"datasets": {"aioe": {"version": "1", "url": "u", "scheme": "soc_2018"}}})

    (release,) = releases_from(cfg)

    assert (release.name, release.version, release.url) == ("aioe", "1", "u")
    assert release.meta["scheme"] == "soc_2018"


def test_missing_dataset_config_is_a_clear_error() -> None:
    with pytest.raises(DatasetConfigError, match="exposure.datasets"):
        releases_from(factor({}))


# ------------------------------------------------------------------ DVI-004 normalize


def test_exposure_scores_get_within_dataset_percentiles() -> None:
    scores, coverage = parse_exposure(
        AIOE_CSV,
        dataset="aioe",
        version="2021.1",
        scheme="soc_2018",
        columns={"occupation_column": "SOC", "title_column": "Title", "score_column": "AIOE"},
    )

    by_code = {s.occupation_code: s for s in scores}
    assert by_code["43-4051"].score == 1.42
    assert by_code["43-4051"].percentile == 1.0  # most exposed in this dataset
    assert by_code["47-2061"].percentile == 0.0
    assert coverage.occupations == 6
    assert coverage.scheme == "soc_2018"


def test_non_numeric_scores_are_counted_never_zero_filled() -> None:
    _, coverage = parse_exposure(
        AIOE_CSV,
        dataset="aioe",
        version="2021.1",
        scheme="soc_2018",
        columns={"occupation_column": "SOC", "score_column": "AIOE"},
    )

    assert coverage.skipped_rows == 1
    assert coverage.reasons == {"non_numeric_score": 1}


def test_run_exposure_writes_scores_and_coverage(
    layout, store_factory, cursors, frozen_now
) -> None:
    local = layout.root / "aioe.csv"
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes(AIOE_CSV)
    cfg = factor(
        {
            "datasets": {
                "aioe": {
                    "version": "2021.1",
                    "path": str(local),
                    "scheme": "soc_2018",
                    "occupation_column": "SOC",
                    "title_column": "Title",
                    "score_column": "AIOE",
                }
            }
        }
    )
    run_ingest(
        AiExposureAdapter(releases_from(cfg)), store_factory("ai_exposure"), cursors, now=frozen_now
    )

    scores_path, coverage_path = run_exposure(cfg, layout)

    rows = [json.loads(line) for line in scores_path.read_text().splitlines() if line]
    assert {r["dataset"] for r in rows} == {"aioe"}
    assert {r["scheme"] for r in rows} == {"soc_2018"}
    (coverage,) = json.loads(coverage_path.read_text())
    assert coverage["occupations"] == 6 and coverage["skipped_rows"] == 1


# ------------------------------------------------------- common occupation key (join)


def test_occupation_codes_canonicalise_to_a_join_key() -> None:
    assert canonical("43-4051.00", "onet_soc").join_key == "soc:43-4051"
    assert canonical("434051", "soc_2018").join_key == "soc:43-4051"
    assert canonical("43-4051", "soc_2010").join_key == "soc:43-4051"
    assert canonical("2511", "isco_08").join_key == "isco:2511"
    assert canonical("2511.0", "isco_08").code == "2511"


def test_unknown_scheme_and_bad_codes_are_flagged_not_guessed() -> None:
    assert canonical("43-4051", "martian_taxonomy").recognised is False
    assert canonical("Customer Service Reps", "soc_2018").recognised is False
    # The code survives unchanged — a silently "fixed" code joins to the wrong occupation.
    assert canonical("Customer Service Reps", "soc_2018").code == "Customer Service Reps"


def test_exposure_rows_carry_the_join_key_for_the_oes_join() -> None:
    scores, _ = parse_exposure(
        AIOE_CSV,
        dataset="aioe",
        version="2021.1",
        scheme="soc_2018",
        columns={"occupation_column": "SOC", "title_column": "Title", "score_column": "AIOE"},
    )

    csr = next(s for s in scores if s.occupation_code == "43-4051")
    assert (csr.occupation_key, csr.occupation_family) == ("soc:43-4051", "soc")
    assert csr.scheme == "soc_2018"  # the dataset's own scheme is kept for provenance


def test_codes_that_do_not_fit_the_scheme_are_reported() -> None:
    csv_bytes = b"SOC,Title,AIOE\nnot-a-code,Mystery Work,0.5\n43-4051,CSRs,1.4\n"

    scores, coverage = parse_exposure(
        csv_bytes,
        dataset="aioe",
        version="2021.1",
        scheme="soc_2018",
        columns={"occupation_column": "SOC", "title_column": "Title", "score_column": "AIOE"},
    )

    assert len(scores) == 2  # kept, with its score
    assert coverage.unrecognised_codes == ("not-a-code",)
    assert coverage.skipped_rows == 0  # it was not skipped, only flagged
