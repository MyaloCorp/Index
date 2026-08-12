"""A trivial adapter over hand-written records.

Exists for two reasons: it is the reference implementation of `Adapter` for DVI-002..006
to copy, and it lets `dvi ingest --source fixture` exercise the whole Stage-1 spine with
no network at all.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from typing import Any

from disruption_index.ingest.base import Adapter, AdapterContext, CursorValue, RawRecord
from disruption_index.ingest.registry import register

DEFAULT_RECORDS: tuple[dict[str, Any], ...] = (
    {"filing": "0000320193-24-000001", "date": "2024-02-01", "cik": "0000320193"},
    {"filing": "0000320193-24-000002", "date": "2024-05-01", "cik": "0000320193"},
    {"filing": "0000320193-24-000003", "date": "2024-08-01", "cik": "0000320193"},
)


class FixtureAdapter(Adapter):
    source = "fixture"

    def __init__(self, records: Sequence[dict[str, Any]] = DEFAULT_RECORDS) -> None:
        self.records = list(records)

    def fetch(
        self, since: CursorValue | None = None, *, partition: str | None = None
    ) -> Iterator[RawRecord]:
        for item in sorted(self.records, key=lambda r: r["date"]):
            cursor = item["date"]
            if not self.is_newer(cursor, since):
                continue
            yield RawRecord(
                record_id=item["filing"],
                cursor=cursor,
                # Canonical JSON: same input must produce byte-identical content, or the
                # content address changes for data that did not.
                content=json.dumps(item, sort_keys=True, separators=(",", ":")).encode(),
                source_uri=f"fixture:///{item['filing']}",
                content_type="application/json",
                meta={"cik": item["cik"]},
            )


@register("fixture")
def _fixture(ctx: AdapterContext) -> Adapter:
    return FixtureAdapter()
