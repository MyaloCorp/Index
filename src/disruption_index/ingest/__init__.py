"""Stage 1 — Ingest.

Shared spine every source drops in behind (§3.1, §4): free default or paid accelerant,
the engine only ever sees `Adapter`.
"""

from disruption_index.ingest import ai_exposure as _ai_exposure  # noqa: F401
from disruption_index.ingest import bls_oes as _bls_oes  # noqa: F401
from disruption_index.ingest import fixture as _fixture  # noqa: F401  — registers sources
from disruption_index.ingest import prices as _prices  # noqa: F401
from disruption_index.ingest import sec_companyfacts as _sec_companyfacts  # noqa: F401
from disruption_index.ingest import sec_fulltext as _sec_fulltext  # noqa: F401
from disruption_index.ingest.base import Adapter, AdapterContext, RawRecord
from disruption_index.ingest.cursor import Cursor, CursorStore
from disruption_index.ingest.http import PoliteClient
from disruption_index.ingest.runner import IngestReport, run_ingest
from disruption_index.ingest.store import RawStore, StoredBlob

__all__ = [
    "Adapter",
    "AdapterContext",
    "RawRecord",
    "Cursor",
    "CursorStore",
    "PoliteClient",
    "RawStore",
    "StoredBlob",
    "IngestReport",
    "run_ingest",
]
