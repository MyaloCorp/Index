"""Incremental cursors (§3.1, §8).

A cursor is the high-water mark of what a source has already given us — the newest EDGAR
accession seen, the last dataset release, the last trading date. Persisting it is what
makes re-runs cheap and idempotent: the scheduled job asks only for what is new.

Cursors are *mutable state*, so they live in `data/state/cursors/`, never inside the
immutable `data/raw/` tree. They are also derived state: delete one and the next run
re-fetches from the beginning, landing on the same content-addressed blobs.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Cursor:
    source: str
    value: str | None = None
    updated_at: str | None = None
    records_seen: int = 0

    def advanced_to(self, value: str, *, records_seen: int, at: datetime | None = None) -> Cursor:
        return Cursor(
            source=self.source,
            value=value,
            updated_at=(at or datetime.now(timezone.utc)).isoformat(),
            records_seen=self.records_seen + records_seen,
        )


class CursorStore:
    """One small JSON file per source."""

    def __init__(self, root: Path | str) -> None:
        self.dir = Path(root) / "cursors"

    def path(self, source: str) -> Path:
        return self.dir / f"{source}.json"

    def load(self, source: str) -> Cursor:
        path = self.path(source)
        if not path.exists():
            return Cursor(source=source)
        return Cursor(**json.loads(path.read_text(encoding="utf-8")))

    def save(self, cursor: Cursor) -> None:
        """Atomic write — a crash mid-save must not leave an unreadable cursor."""
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.path(cursor.source)
        payload = json.dumps(asdict(cursor), indent=2, sort_keys=True) + "\n"
        fd, tmp_name = tempfile.mkstemp(dir=self.dir, suffix=".part")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def reset(self, source: str) -> None:
        """Force a full re-fetch on the next run (backfill / recovery)."""
        self.path(source).unlink(missing_ok=True)
