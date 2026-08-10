from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from itertools import count
from pathlib import Path

import pytest

from disruption_index.ingest import CursorStore, RawStore
from disruption_index.paths import DataLayout

FIXED_NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


@pytest.fixture
def layout(tmp_path: Path) -> DataLayout:
    return DataLayout.at(tmp_path)


@pytest.fixture
def store(layout: DataLayout) -> RawStore:
    return RawStore(layout.raw, "fixture")


@pytest.fixture
def store_factory(layout: DataLayout) -> Callable[[str], RawStore]:
    return lambda source: RawStore(layout.raw, source)


@pytest.fixture
def cursors(layout: DataLayout) -> CursorStore:
    return CursorStore(layout.state)


@pytest.fixture
def frozen_now() -> Callable[[], datetime]:
    """Deterministic clock — fetch times must not make identical runs differ."""
    return lambda: FIXED_NOW


@pytest.fixture
def fake_sleep() -> tuple[Callable[[float], None], list[float]]:
    calls: list[float] = []
    return calls.append, calls


@pytest.fixture
def tick_clock() -> Callable[[], float]:
    ticks = count(0, 1000.0)  # always far past any rate-limit interval
    return lambda: next(ticks)
