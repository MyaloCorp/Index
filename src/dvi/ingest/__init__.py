"""Stage 1 — Ingest.

Shared spine every source drops in behind (§3.1, §4): free default or paid accelerant,
the engine only ever sees `Adapter`.
"""

from dvi.ingest.base import Adapter, RawRecord
from dvi.ingest.cursor import Cursor, CursorStore
from dvi.ingest.http import PoliteClient
from dvi.ingest.runner import IngestReport, run_ingest
from dvi.ingest.store import RawStore, StoredBlob

from dvi.ingest import fixture as _fixture  # noqa: F401  — registers the demo source

__all__ = [
    "Adapter",
    "RawRecord",
    "Cursor",
    "CursorStore",
    "PoliteClient",
    "RawStore",
    "StoredBlob",
    "IngestReport",
    "run_ingest",
]
