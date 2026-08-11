from __future__ import annotations

from disruption_index.ingest import Cursor, CursorStore

from .conftest import FIXED_NOW


def test_missing_cursor_reads_as_empty(cursors: CursorStore) -> None:
    cursor = cursors.load("fixture")
    assert cursor == Cursor(source="fixture")
    assert cursor.value is None  # None => full backfill


def test_round_trip(cursors: CursorStore) -> None:
    cursors.save(cursors.load("fixture").advanced_to("2024-08-01", records_seen=3, at=FIXED_NOW))

    reloaded = cursors.load("fixture")
    assert reloaded.value == "2024-08-01"
    assert reloaded.records_seen == 3
    assert reloaded.updated_at == FIXED_NOW.isoformat()


def test_records_seen_accumulates_across_runs(cursors: CursorStore) -> None:
    first = cursors.load("fixture").advanced_to("2024-05-01", records_seen=2, at=FIXED_NOW)
    cursors.save(first)
    cursors.save(cursors.load("fixture").advanced_to("2024-08-01", records_seen=1, at=FIXED_NOW))

    assert cursors.load("fixture").records_seen == 3


def test_reset_forces_full_backfill(cursors: CursorStore) -> None:
    cursors.save(cursors.load("fixture").advanced_to("2024-08-01", records_seen=3, at=FIXED_NOW))
    cursors.reset("fixture")

    assert cursors.load("fixture").value is None
    cursors.reset("fixture")  # idempotent


def test_cursors_live_outside_the_raw_tree(cursors: CursorStore, layout) -> None:
    cursors.save(cursors.load("fixture").advanced_to("2024-08-01", records_seen=1, at=FIXED_NOW))
    assert layout.raw not in cursors.path("fixture").parents
