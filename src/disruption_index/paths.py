"""Layered data-store layout (§3).

raw/       immutable, write-once audit trail of every source response
interim/   normalized/entity-resolved intermediates
processed/ scored, publishable outputs
state/     mutable operational state (ingest cursors) — deliberately NOT under raw/
cache/     throwaway HTTP cache; safe to delete at any time
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

DEFAULT_DATA_ROOT = Path("data")


@dataclass(frozen=True)
class DataLayout:
    root: Path = DEFAULT_DATA_ROOT

    @classmethod
    def at(cls, root: Path | str) -> DataLayout:
        return cls(Path(root))

    @property
    def raw(self) -> Path:
        return self.root / "raw"

    @property
    def interim(self) -> Path:
        return self.root / "interim"

    @property
    def processed(self) -> Path:
        return self.root / "processed"

    @property
    def state(self) -> Path:
        return self.root / "state"

    @property
    def cache(self) -> Path:
        return self.root / "cache"
