from __future__ import annotations

import hashlib
import json
import os
import stat

import pytest

from disruption_index.ingest import RawRecord, RawStore
from disruption_index.ingest.store import RawStoreError

from .conftest import FIXED_NOW


def record(
    content: bytes = b'{"a":1}', record_id: str = "r1", cursor: str = "2024-01-01"
) -> RawRecord:
    return RawRecord(
        record_id=record_id,
        cursor=cursor,
        content=content,
        source_uri="fixture:///r1",
        meta={"cik": "0000320193"},
    )


def test_blob_is_content_addressed(store: RawStore) -> None:
    rec = record()
    blob = store.write(rec, fetched_at=FIXED_NOW)

    digest = hashlib.sha256(rec.content).hexdigest()
    assert blob.path.name == f"{digest}.json"
    assert blob.path.parent.name == digest[:2]
    assert store.read(digest) == rec.content


def test_manifest_traces_back_to_source_and_fetch_time(store: RawStore) -> None:
    store.write(record(), fetched_at=FIXED_NOW)

    (entry,) = list(store.entries())
    assert entry.source_uri == "fixture:///r1"
    assert entry.fetched_at == FIXED_NOW.isoformat()
    assert entry.record_id == "r1"
    assert entry.meta == {"cik": "0000320193"}
    assert entry.size_bytes == 7
    assert json.loads(store.read(entry.digest)) == {"a": 1}


def test_blobs_are_read_only_after_write(store: RawStore) -> None:
    blob = store.write(record(), fetched_at=FIXED_NOW)
    assert not blob.path.stat().st_mode & stat.S_IWRITE
    with pytest.raises(PermissionError):
        blob.path.write_bytes(b"tampered")


def test_rewriting_identical_record_is_a_noop(store: RawStore) -> None:
    first = store.write(record(), fetched_at=FIXED_NOW)
    manifest_after_first = store.manifest_path.read_bytes()

    second = store.write(record(), fetched_at=FIXED_NOW)

    assert first.written is True
    assert second.written is False
    assert store.manifest_path.read_bytes() == manifest_after_first
    assert len(list(store.entries())) == 1


def test_changed_bytes_for_same_record_id_are_stored_alongside(store: RawStore) -> None:
    """Restatements are new evidence, not overwrites — both versions stay auditable."""
    store.write(record(content=b'{"a":1}'), fetched_at=FIXED_NOW)
    store.write(record(content=b'{"a":2}'), fetched_at=FIXED_NOW)

    entries = list(store.entries())
    assert len({e.digest for e in entries}) == 2
    assert {e.record_id for e in entries} == {"r1"}


def test_verify_detects_tampering(store: RawStore) -> None:
    blob = store.write(record(), fetched_at=FIXED_NOW)
    assert store.verify() == []

    os.chmod(blob.path, stat.S_IWRITE | stat.S_IREAD)
    blob.path.write_bytes(b'{"a":999}')
    assert store.verify() == [blob.entry.digest]


def test_size_mismatch_on_existing_blob_raises(store: RawStore) -> None:
    rec = record()
    blob = store.write(rec, fetched_at=FIXED_NOW)
    os.chmod(blob.path, stat.S_IWRITE | stat.S_IREAD)
    blob.path.write_bytes(b"longer content than before")

    # A different record_id pointing at the same digest re-checks the stored blob.
    with pytest.raises(RawStoreError):
        store.write(record(record_id="r2"), fetched_at=FIXED_NOW)
