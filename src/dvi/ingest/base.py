"""Adapter contract — the one interface every source implements (§3.1, §4).

Design rule: swapping a free source for a paid accelerant is a *config* change, never an
engine change. That only holds if adapters stay dumb: an adapter fetches bytes and labels
them. It does not parse, normalize, score, or decide what to keep. Anything an adapter
"cleans" is evidence we can never re-derive, because `data/raw/` is written once and the
upstream API will not serve the same bytes again next quarter.
"""

from __future__ import annotations

import hashlib
import mimetypes
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar, Iterable, Iterator

# Cursor markers are opaque strings. Adapters MUST choose an encoding that sorts
# lexicographically in fetch order (ISO-8601 timestamps, zero-padded EDGAR accession
# numbers, monotonic page tokens). That single constraint is what lets the runner do
# incremental fetches without knowing anything about the source.
CursorValue = str


@dataclass(frozen=True, slots=True)
class RawRecord:
    """One verbatim source response, plus the provenance needed to audit it later (§9)."""

    record_id: str
    """Stable, source-native identity (accession number, dataset release, ticker+date)."""

    cursor: CursorValue
    """Monotonic marker for this record; the max seen becomes the next `since`."""

    content: bytes
    """Exactly what the source returned. Not re-encoded, not pretty-printed."""

    source_uri: str
    """Where it came from — URL, or `file://`/`fixture:` for local sources."""

    content_type: str = "application/json"
    meta: dict[str, Any] = field(default_factory=dict)
    """Adapter-supplied breadcrumbs (HTTP status, params, dataset version). Audit only."""

    @property
    def digest(self) -> str:
        """Content address: sha256 of the bytes. Identical bytes => identical blob."""
        return hashlib.sha256(self.content).hexdigest()

    @property
    def suffix(self) -> str:
        base = self.content_type.split(";", 1)[0].strip()
        return {
            "application/json": ".json",
            "text/csv": ".csv",
            "text/html": ".html",
            "text/plain": ".txt",
            "application/xml": ".xml",
            "text/xml": ".xml",
        }.get(base) or mimetypes.guess_extension(base) or ".bin"


class Adapter(ABC):
    """Base class for every ingest source.

    Subclasses implement exactly one method, `fetch`. Everything else — writing,
    de-duplication, cursor persistence, reporting — belongs to the runner, so all
    adapters behave identically under re-run.
    """

    source: ClassVar[str]
    """Short slug; also the `data/raw/<source>/` partition. e.g. "sec_companyfacts"."""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if not getattr(cls, "__abstractmethods__", None) and not getattr(cls, "source", ""):
            raise TypeError(f"{cls.__name__} must declare a `source` slug")

    @abstractmethod
    def fetch(self, since: CursorValue | None = None) -> Iterable[RawRecord]:
        """Yield records strictly newer than `since` (all records when `since` is None).

        Yield lazily where the source allows it: the runner writes each record as it
        arrives, so a mid-run failure still leaves the earlier blobs durably stored.

        Best-effort filtering is fine — the runner re-checks `is_newer` and drops
        anything stale, so a source that can only page by day cannot corrupt the cursor.
        """

    def is_newer(self, cursor: CursorValue, since: CursorValue | None) -> bool:
        """Ordering over cursor markers. Override for non-lexicographic schemes."""
        return since is None or cursor > since

    def latest(self, cursors: Iterable[CursorValue]) -> CursorValue | None:
        newest: CursorValue | None = None
        for c in cursors:
            if self.is_newer(c, newest):
                newest = c
        return newest

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{type(self).__name__} source={self.source!r}>"


class StaticAdapter(Adapter):
    """In-memory adapter over a fixed record list — fixtures, tests, and vendored files."""

    source = "static"

    def __init__(self, records: Iterable[RawRecord], source: str | None = None) -> None:
        self._records = list(records)
        if source:
            self.source = source

    def fetch(self, since: CursorValue | None = None) -> Iterator[RawRecord]:
        for record in sorted(self._records, key=lambda r: r.cursor):
            if self.is_newer(record.cursor, since):
                yield record
