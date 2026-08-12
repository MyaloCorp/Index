"""The one place ingest actually happens.

Adapters yield records; this runner decides what is new, writes it once, advances the
cursor, and reports. Keeping that logic here (not in adapters) is what guarantees every
source — free or paid — is idempotent under re-run in exactly the same way (§8).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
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
    partitions: int = 1
    failures: tuple[str, ...] = ()
    """Partitions that raised. One bad CIK must not lose the other 200 partitions' work."""
    touched: tuple[str, ...] = ()
    """Tickers whose data actually changed — what a scheduled job needs to act on."""

    @property
    def is_noop(self) -> bool:
        return self.written == 0 and self.cursor_before == self.cursor_after


def cursor_key(source: str, partition: str | None) -> str:
    # `__` not `:` — cursor keys become filenames, and Windows rejects colons.
    return source if partition is None else f"{source}__{partition}"


def run_ingest(
    adapter: Adapter,
    store: RawStore,
    cursors: CursorStore,
    *,
    limit: int | None = None,
    dry_run: bool = False,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> IngestReport:
    parts = adapter.partitions()
    if parts is None:
        return _ingest_partition(adapter, store, cursors, None, limit, dry_run, now)

    merged = IngestReport(source=adapter.source, partitions=len(parts))
    for partition in parts:
        try:
            one = _ingest_partition(adapter, store, cursors, partition, limit, dry_run, now)
        except Exception:
            # Degrade, don't crash: a delisted ticker or a 404 on one entity is normal.
            log.exception("%s[%s]: partition failed", adapter.source, partition)
            merged = replace(merged, failures=(*merged.failures, partition))
            continue
        merged = replace(
            merged,
            fetched=merged.fetched + one.fetched,
            written=merged.written + one.written,
            deduplicated=merged.deduplicated + one.deduplicated,
            skipped_stale=merged.skipped_stale + one.skipped_stale,
            bytes_written=merged.bytes_written + one.bytes_written,
            touched=tuple(sorted({*merged.touched, *one.touched})),
        )
    log.info(
        "%s: %d partitions, written=%d deduped=%d failed=%d",
        adapter.source,
        merged.partitions,
        merged.written,
        merged.deduplicated,
        len(merged.failures),
    )
    return merged


def _ingest_partition(
    adapter: Adapter,
    store: RawStore,
    cursors: CursorStore,
    partition: str | None,
    limit: int | None,
    dry_run: bool,
    now: Callable[[], datetime],
) -> IngestReport:
    key = cursor_key(adapter.source, partition)
    cursor = cursors.load(key)
    since = cursor.value
    newest = since
    fetched = written = deduped = stale = size = 0
    touched: set[str] = set()

    records = (
        adapter.fetch(since) if partition is None else adapter.fetch(since, partition=partition)
    )
    for record in records:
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
                if record.meta.get("ticker"):
                    touched.add(str(record.meta["ticker"]))
            else:
                deduped += 1
        if adapter.is_newer(record.cursor, newest):
            newest = record.cursor
        if limit is not None and fetched >= limit:
            log.info("%s: stopping at --limit %d", key, limit)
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
        cursor_after=since if dry_run else cursors.load(key).value,
        touched=tuple(sorted(touched)),
    )
    log.info(
        "%s: fetched=%d written=%d deduped=%d stale=%d cursor %s -> %s",
        key,
        report.fetched,
        report.written,
        report.deduplicated,
        report.skipped_stale,
        report.cursor_before,
        report.cursor_after,
    )
    return report
