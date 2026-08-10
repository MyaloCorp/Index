"""The one place ingest actually happens.

Adapters yield records; this runner decides what is new, writes it once, advances the
cursor, and reports. Keeping that logic here (not in adapters) is what guarantees every
source — free or paid — is idempotent under re-run in exactly the same way (§8).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from disruption_index.ingest.base import Adapter
from disruption_index.ingest.cursor import CursorStore
from disruption_index.ingest.store import RawStore

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class IngestReport:
    source: str
    fetched: int = 0
    written: int = 0
    deduplicated: int = 0
    """Records the adapter re-yielded whose exact bytes were already stored."""
    skipped_stale: int = 0
    """Records at or behind the cursor — the adapter over-fetched; the runner filtered."""
    bytes_written: int = 0
    cursor_before: str | None = None
    cursor_after: str | None = None

    @property
    def is_noop(self) -> bool:
        return self.written == 0 and self.cursor_before == self.cursor_after


def run_ingest(
    adapter: Adapter,
    store: RawStore,
    cursors: CursorStore,
    *,
    limit: int | None = None,
    dry_run: bool = False,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> IngestReport:
    cursor = cursors.load(adapter.source)
    since = cursor.value
    newest = since
    fetched = written = deduped = stale = size = 0

    for record in adapter.fetch(since):
        fetched += 1
        if not adapter.is_newer(record.cursor, since):
            stale += 1
            continue
        if dry_run:
            written += 1
        else:
            blob = store.write(record, fetched_at=now())
            if blob.written:
                written += 1
                size += blob.entry.size_bytes
            else:
                deduped += 1
        if adapter.is_newer(record.cursor, newest):
            newest = record.cursor
        if limit is not None and fetched >= limit:
            log.info("%s: stopping at --limit %d", adapter.source, limit)
            break

    if newest is not None and newest != since and not dry_run:
        cursors.save(cursor.advanced_to(newest, records_seen=written + deduped, at=now()))

    report = IngestReport(
        source=adapter.source,
        fetched=fetched,
        written=written,
        deduplicated=deduped,
        skipped_stale=stale,
        bytes_written=size,
        cursor_before=since,
        cursor_after=since if dry_run else cursors.load(adapter.source).value,
    )
    log.info(
        "%s: fetched=%d written=%d deduped=%d stale=%d cursor %s -> %s",
        report.source,
        report.fetched,
        report.written,
        report.deduplicated,
        report.skipped_stale,
        report.cursor_before,
        report.cursor_after,
    )
    return report
