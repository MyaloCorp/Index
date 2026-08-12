"""Static dataset releases — the shape both DVI-004 and DVI-005 need.

EDGAR is a stream; academic exposure datasets and the BLS matrix are not. They are files
published once and revised rarely, so "incremental" here means: fetch a *pinned release*,
and refetch only when the pinned version changes or the server says the file did.

Cursor: `"<version>|<last-modified>"`. Version comes from config, so bumping a release is
a config edit — the same rule as swapping a source (§4). A release with no version pinned
is refused rather than silently tracking whatever the URL serves today; an exposure score
that changes underneath a published index would quietly falsify our own backtest.

Releases may be `url:` (fetched politely) or `path:` (a vendored local copy, for datasets
distributed as a download form or a login-walled zip). Neither configured is an error we
raise loudly, because guessing a URL is how you end up ingesting the wrong table.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from disruption_index.ingest.base import Adapter, CursorValue, RawRecord
from disruption_index.ingest.http import PoliteClient

log = logging.getLogger(__name__)


class DatasetConfigError(ValueError):
    """A release is unusable as configured — say so instead of fetching something wrong."""


@dataclass(frozen=True, slots=True)
class DatasetRelease:
    name: str
    version: str = ""
    url: str = ""
    path: str = ""
    media_type: str = ""
    meta: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_config(cls, name: str, block: Mapping[str, Any]) -> DatasetRelease:
        known = {"version", "url", "path", "media_type"}
        return cls(
            name=name,
            version=str(block.get("version", "")).strip(),
            url=str(block.get("url", "")).strip(),
            path=str(block.get("path", "")).strip(),
            media_type=str(block.get("media_type", "")).strip(),
            meta={k: v for k, v in block.items() if k not in known},
        )

    def validate(self) -> None:
        if not self.version:
            raise DatasetConfigError(
                f"{self.name}: pin a `version` — an unpinned dataset can change under a "
                "published index and silently falsify the backtest"
            )
        if not self.url and not self.path:
            raise DatasetConfigError(
                f"{self.name}: set `url` (release download) or `path` (vendored copy)"
            )


def _guess_media_type(name: str) -> str:
    suffix = Path(name).suffix.lower()
    return {
        ".csv": "text/csv",
        ".tsv": "text/tab-separated-values",
        ".json": "application/json",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".xls": "application/vnd.ms-excel",
        ".zip": "application/zip",
    }.get(suffix, "application/octet-stream")


class DatasetAdapter(Adapter):
    """One partition per configured release; the release *is* the unit of change."""

    shared_base = True  # DVI-004 and DVI-005 subclass this; it is never a source itself

    def __init__(
        self,
        releases: Sequence[DatasetRelease],
        *,
        user_agent: str = "",
        client: PoliteClient | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        self.releases = {r.name: r for r in releases}
        self.user_agent = user_agent
        self.cache_dir = cache_dir
        self._injected = client

    @property
    def client(self) -> PoliteClient:
        if self._injected is None:
            self._injected = PoliteClient(self.user_agent, cache_dir=self.cache_dir)
        return self._injected

    def partitions(self) -> Sequence[str]:
        return sorted(self.releases)

    def fetch(
        self, since: CursorValue | None = None, *, partition: str | None = None
    ) -> Iterator[RawRecord]:
        if partition is None:
            for name in self.partitions():
                yield from self.fetch(since, partition=name)
            return

        release = self.releases[partition]
        release.validate()

        if release.path:
            source_path = Path(release.path)
            if not source_path.exists():
                raise DatasetConfigError(f"{release.name}: vendored file not found: {source_path}")
            content = source_path.read_bytes()
            source_uri = source_path.resolve().as_uri()
            stamp = ""
            media_type = release.media_type or _guess_media_type(source_path.name)
        else:
            if since is not None and since.split("|", 1)[0] == release.version:
                # This pinned version is already ingested. The pin is the contract: the
                # file cannot change under us without a config edit, so skip the download.
                log.debug("%s: already at %s", release.name, since)
                return
            response = self.client.get(release.url)
            content = response.content
            source_uri = release.url
            stamp = response.headers.get("last-modified", "")
            served = response.content_type
            if served in ("", "application/octet-stream"):
                # Static-file hosts often serve datasets as octet-stream; the URL suffix
                # is the better hint for whoever opens the blob later.
                served = _guess_media_type(release.url)
            media_type = release.media_type or served

        yield RawRecord(
            record_id=f"{release.name}@{release.version}",
            cursor=f"{release.version}|{stamp}",
            content=content,
            source_uri=source_uri,
            content_type=media_type,
            meta={"dataset": release.name, "version": release.version, **dict(release.meta)},
        )
