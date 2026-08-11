"""Polite HTTP client for adapters.

Free sources are free because we behave. SEC EDGAR in particular will block a client that
omits a descriptive `User-Agent` or exceeds ~10 requests/second, so those rules are
enforced here once rather than re-implemented (differently, wrongly) in six adapters.

Three concerns, all injectable so tests stay deterministic:

* **rate limiting** — a minimum interval between requests to the same host;
* **retry/backoff** — exponential backoff on 429/5xx and transport errors, honouring
  `Retry-After` when the server sends one;
* **caching** — an on-disk response cache for local iteration. It is a *convenience*,
  never the audit trail: `data/raw/` is the record of what a source actually said.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
SEC_MIN_INTERVAL = 0.11  # ~9 req/s, under EDGAR's 10 req/s ceiling


class PolitenessError(ValueError):
    """Raised when a client is configured in a way a free source would rightly block."""


@dataclass(frozen=True, slots=True)
class HttpResponse:
    url: str
    status_code: int
    content: bytes
    headers: dict[str, str] = field(default_factory=dict)
    from_cache: bool = False

    def json(self) -> Any:
        return json.loads(self.content)

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "application/octet-stream")


class PoliteClient:
    def __init__(
        self,
        user_agent: str,
        *,
        min_interval: float = SEC_MIN_INTERVAL,
        max_retries: int = 4,
        backoff: float = 1.0,
        max_backoff: float = 60.0,
        timeout: float = 30.0,
        cache_dir: Path | str | None = None,
        cache_ttl: float | None = 3600.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if "@" not in user_agent or len(user_agent) < 10:
            raise PolitenessError(
                "user_agent must identify the operator and a contact address, "
                'e.g. "DVI research bot (you@example.com)"'
            )
        self.user_agent = user_agent
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.backoff = backoff
        self.max_backoff = max_backoff
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.cache_ttl = cache_ttl
        self._sleep = sleep
        self._clock = clock
        self._last_request: dict[str, float] = {}
        self._client = httpx.Client(
            timeout=timeout,
            transport=transport,
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
            follow_redirects=True,
        )

    # ------------------------------------------------------------------ public

    def get(
        self,
        url: str,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        full_url = f"{url}?{urlencode(sorted(params.items()))}" if params else url

        cached = self._cache_get(full_url)
        if cached is not None:
            return cached

        response = self._get_with_retries(full_url, headers)
        self._cache_put(full_url, response)
        return response

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PoliteClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------- internals

    def _get_with_retries(self, url: str, headers: Mapping[str, str] | None) -> HttpResponse:
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._throttle(url)
            try:
                raw = self._client.get(url, headers=dict(headers or {}))
            except httpx.TransportError as exc:  # DNS, connect, read timeouts
                last_error = exc
            else:
                if raw.status_code not in RETRY_STATUS:
                    raw.raise_for_status()
                    return HttpResponse(
                        url=str(raw.url),
                        status_code=raw.status_code,
                        content=raw.content,
                        headers={k.lower(): v for k, v in raw.headers.items()},
                    )
                last_error = httpx.HTTPStatusError(
                    f"{raw.status_code} from {url}", request=raw.request, response=raw
                )
                retry_after = _retry_after(raw)
                if attempt < self.max_retries:
                    self._sleep(retry_after if retry_after is not None else self._delay(attempt))
                continue

            if attempt < self.max_retries:
                self._sleep(self._delay(attempt))

        assert last_error is not None
        raise last_error

    def _delay(self, attempt: int) -> float:
        return float(min(self.backoff * (2**attempt), self.max_backoff))

    def _throttle(self, url: str) -> None:
        host = urlsplit(url).netloc
        last = self._last_request.get(host)
        now = self._clock()
        if last is not None:
            wait = self.min_interval - (now - last)
            if wait > 0:
                self._sleep(wait)
                now = self._clock()
        self._last_request[host] = now

    def _cache_key(self, url: str) -> Path:
        assert self.cache_dir is not None
        return self.cache_dir / f"{hashlib.sha256(url.encode()).hexdigest()}.json"

    def _cache_get(self, url: str) -> HttpResponse | None:
        if self.cache_dir is None:
            return None
        path = self._cache_key(url)
        if not path.exists():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        if self.cache_ttl is not None and time.time() - payload["stored_at"] > self.cache_ttl:
            return None
        return HttpResponse(
            url=payload["url"],
            status_code=payload["status_code"],
            content=bytes.fromhex(payload["content_hex"]),
            headers=payload["headers"],
            from_cache=True,
        )

    def _cache_put(self, url: str, response: HttpResponse) -> None:
        if self.cache_dir is None:
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._cache_key(url).write_text(
            json.dumps(
                {
                    "url": response.url,
                    "status_code": response.status_code,
                    "headers": response.headers,
                    "content_hex": response.content.hex(),
                    "stored_at": time.time(),
                }
            ),
            encoding="utf-8",
        )


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if not value:
        return None
    try:
        return float(str(value))
    except ValueError:  # HTTP-date form; back off conservatively instead of parsing
        return None
