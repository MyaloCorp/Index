"""Immutable, content-addressable raw store (§9).

Layout, per source:

    data/raw/<source>/manifest.jsonl        append-only fetch log (provenance)
    data/raw/<source>/blobs/<ab>/<sha256><ext>   write-once payloads

Two separate ideas, deliberately:

* the **blob** is the bytes, named by their own sha256 — so a payload can never be
  silently edited, and two fetches of unchanged data cost one file;
* the **manifest line** is the *event*: which record, from which URI, at what time,
  under which cursor. That is the audit trail back to source + fetch time.

Blobs are written atomically (temp file + rename) and then marked read-only, so a crash
mid-write can never leave a half-record that looks complete to a later stage.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from disruption_index.ingest.base import RawRecord

MANIFEST_NAME = "manifest.jsonl"


class RawStoreError(RuntimeError):
    """Raised when the store's write-once guarantee is violated."""


@dataclass(frozen=True, slots=True)
class ManifestEntry:
    """One fetch event."""

    record_id: str
    digest: str
    cursor: str
    source_uri: str
    content_type: str
    size_bytes: int
    fetched_at: str
    blob_path: str
    meta: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_json(cls, line: str) -> ManifestEntry:
        return cls(**json.loads(line))


@dataclass(frozen=True, slots=True)
class StoredBlob:
    entry: ManifestEntry
    path: Path
    written: bool
    """False when the exact bytes were already stored (re-fetch of unchanged data)."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


class RawStore:
    """Write-once store for one source's responses."""

    def __init__(self, root: Path | str, source: str) -> None:
        self.source = source
        self.dir = Path(root) / source
        self.blobs = self.dir / "blobs"
        self.manifest_path = self.dir / MANIFEST_NAME
        self._seen: set[tuple[str, str]] | None = None

    # ---------------------------------------------------------------- reading

    def entries(self) -> Iterator[ManifestEntry]:
        if not self.manifest_path.exists():
            return
        with self.manifest_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    yield ManifestEntry.from_json(line)

    def read(self, digest: str) -> bytes:
        return self.blob_path(digest).read_bytes()

    def blob_path(self, digest: str, suffix: str = "") -> Path:
        """Content address → filesystem path (2-char fan-out keeps directories small)."""
        if not suffix:
            match = next(self.blobs.glob(f"{digest[:2]}/{digest}.*"), None)
            if match is None:
                raise FileNotFoundError(f"no blob for digest {digest}")
            return match
        return self.blobs / digest[:2] / f"{digest}{suffix}"

    def has(self, record_id: str, digest: str) -> bool:
        """Has this exact (record, bytes) pair already been ingested?"""
        if self._seen is None:
            self._seen = {(e.record_id, e.digest) for e in self.entries()}
        return (record_id, digest) in self._seen

    # ---------------------------------------------------------------- writing

    def write(self, record: RawRecord, fetched_at: datetime | None = None) -> StoredBlob:
        """Store `record` verbatim and log the fetch. Idempotent per (record_id, bytes)."""
        digest = record.digest
        path = self.blob_path(digest, record.suffix)

        if self.has(record.record_id, digest):
            # Same record, same bytes: re-running changes nothing on disk. Returning the
            # existing entry (rather than appending a duplicate line) is what makes a
            # re-run a true no-op instead of a slowly-growing manifest.
            return StoredBlob(
                entry=self._entry_for(record.record_id, digest), path=path, written=False
            )

        newly_written = not path.exists()
        if newly_written:
            self._write_blob(path, record.content)
        elif path.stat().st_size != len(record.content):
            # sha256 collision or external tampering — either way, do not proceed.
            raise RawStoreError(f"blob {path} exists with different size; raw store is corrupt")

        entry = ManifestEntry(
            record_id=record.record_id,
            digest=digest,
            cursor=record.cursor,
            source_uri=record.source_uri,
            content_type=record.content_type,
            size_bytes=len(record.content),
            fetched_at=(fetched_at or _utcnow()).isoformat(),
            blob_path=path.relative_to(self.dir).as_posix(),
            meta=dict(record.meta),
        )
        self._append(entry)
        return StoredBlob(entry=entry, path=path, written=newly_written)

    def _write_blob(self, path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".part")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(content)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)  # atomic: readers see all-or-nothing
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        os.chmod(path, stat.S_IREAD)  # write-once, enforced by the filesystem

    def _append(self, entry: ManifestEntry) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        line = json.dumps(asdict(entry), sort_keys=True, separators=(",", ":"))
        with self.manifest_path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line + "\n")
        if self._seen is not None:
            self._seen.add((entry.record_id, entry.digest))

    def _entry_for(self, record_id: str, digest: str) -> ManifestEntry:
        for entry in self.entries():
            if entry.record_id == record_id and entry.digest == digest:
                return entry
        raise KeyError((record_id, digest))  # pragma: no cover - guarded by has()

    # ------------------------------------------------------------ maintenance

    def verify(self) -> list[str]:
        """Re-hash every blob; return digests whose bytes no longer match their name."""
        import hashlib

        bad: list[str] = []
        for entry in self.entries():
            path = self.dir / entry.blob_path
            if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != entry.digest:
                bad.append(entry.digest)
        return bad
