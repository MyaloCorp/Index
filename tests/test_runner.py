"""Acceptance criteria for DVI-001, executable."""

from __future__ import annotations

from typing import Any

from disruption_index.ingest import CursorStore, RawStore, run_ingest
from disruption_index.ingest.fixture import DEFAULT_RECORDS, FixtureAdapter

LATER_RECORD: dict[str, Any] = {
    "filing": "0000320193-24-000004",
    "date": "2024-11-01",
    "cik": "0000320193",
}


def snapshot(store: RawStore) -> tuple[bytes, list[str]]:
    blobs = sorted(
        p.relative_to(store.dir).as_posix() for p in store.blobs.rglob("*") if p.is_file()
    )
    return store.manifest_path.read_bytes(), blobs


def test_fixture_adapter_round_trips_deterministically(
    store: RawStore, cursors: CursorStore, frozen_now, tmp_path
) -> None:
    report = run_ingest(FixtureAdapter(), store, cursors, now=frozen_now)

    assert (report.written, report.deduplicated, report.skipped_stale) == (3, 0, 0)
    assert report.cursor_before is None
    assert report.cursor_after == "2024-08-01"

    manifest, blobs = snapshot(store)
    assert len(blobs) == 3
    for entry in store.entries():
        assert (store.dir / entry.blob_path).read_bytes() == store.read(entry.digest)

    # Same records + same clock => a store built from scratch elsewhere is byte-identical.
    elsewhere = RawStore(tmp_path / "other" / "raw", "fixture")
    run_ingest(
        FixtureAdapter(), elsewhere, CursorStore(tmp_path / "other" / "state"), now=frozen_now
    )
    assert snapshot(elsewhere) == (manifest, blobs)


def test_rerun_with_unchanged_cursor_is_a_noop(
    store: RawStore, cursors: CursorStore, frozen_now
) -> None:
    run_ingest(FixtureAdapter(), store, cursors, now=frozen_now)
    before = snapshot(store)

    second = run_ingest(FixtureAdapter(), store, cursors, now=frozen_now)

    assert second.fetched == 0  # the adapter never even asked for old records
    assert second.written == 0
    assert second.is_noop
    assert snapshot(store) == before


def test_advancing_the_cursor_fetches_only_new_records(
    store: RawStore, cursors: CursorStore, frozen_now
) -> None:
    run_ingest(FixtureAdapter(), store, cursors, now=frozen_now)

    report = run_ingest(
        FixtureAdapter([*DEFAULT_RECORDS, LATER_RECORD]), store, cursors, now=frozen_now
    )

    assert report.fetched == 1
    assert report.written == 1
    assert report.cursor_after == "2024-11-01"
    assert len(list(store.entries())) == 4
    assert cursors.load("fixture").records_seen == 4


def test_over_fetching_adapter_cannot_move_the_cursor_backwards(
    store: RawStore, cursors: CursorStore, frozen_now
) -> None:
    """Sources that can only page coarsely re-serve old rows; the runner filters them."""

    class SloppyAdapter(FixtureAdapter):
        source = "fixture"

        def fetch(self, since=None):  # ignores `since` entirely
            return super().fetch(None)

    run_ingest(FixtureAdapter(), store, cursors, now=frozen_now)
    before = snapshot(store)

    report = run_ingest(
        SloppyAdapter([*DEFAULT_RECORDS, LATER_RECORD]), store, cursors, now=frozen_now
    )

    assert report.skipped_stale == 3
    assert report.written == 1
    assert report.cursor_after == "2024-11-01"
    assert snapshot(store)[1] != before[1]  # exactly one new blob


def test_limit_stops_early_but_keeps_the_cursor_consistent(
    store: RawStore, cursors: CursorStore, frozen_now
) -> None:
    report = run_ingest(FixtureAdapter(), store, cursors, limit=2, now=frozen_now)

    assert report.written == 2
    assert report.cursor_after == "2024-05-01"

    resumed = run_ingest(FixtureAdapter(), store, cursors, now=frozen_now)
    assert resumed.written == 1
    assert resumed.cursor_after == "2024-08-01"


def test_dry_run_writes_nothing(store: RawStore, cursors: CursorStore, frozen_now) -> None:
    report = run_ingest(FixtureAdapter(), store, cursors, dry_run=True, now=frozen_now)

    assert report.written == 3
    assert not store.manifest_path.exists()
    assert cursors.load("fixture").value is None


def test_deleted_cursor_replays_onto_the_same_blobs(
    store: RawStore, cursors: CursorStore, frozen_now
) -> None:
    run_ingest(FixtureAdapter(), store, cursors, now=frozen_now)
    before = snapshot(store)
    cursors.reset("fixture")

    report = run_ingest(FixtureAdapter(), store, cursors, now=frozen_now)

    assert (report.fetched, report.written, report.deduplicated) == (3, 0, 3)
    assert snapshot(store) == before  # content addressing makes replay free
