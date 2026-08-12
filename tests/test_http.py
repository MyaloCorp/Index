from __future__ import annotations

import httpx
import pytest

from disruption_index.ingest import PoliteClient
from disruption_index.ingest.http import PolitenessError

UA = "DVI research bot (ops@example.com)"


def client(handler, **kwargs) -> PoliteClient:
    kwargs.setdefault("backoff", 1.0)
    return PoliteClient(UA, transport=httpx.MockTransport(handler), **kwargs)


def test_anonymous_user_agent_is_refused() -> None:
    with pytest.raises(PolitenessError):
        PoliteClient("python-httpx")


def test_sends_descriptive_user_agent(fake_sleep, tick_clock) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["user-agent"])
        return httpx.Response(200, json={"ok": True})

    sleep, _ = fake_sleep
    with client(handler, sleep=sleep, clock=tick_clock) as c:
        assert c.get("https://data.sec.gov/x.json").json() == {"ok": True}
    assert seen == [UA]


def test_retries_with_exponential_backoff_then_succeeds(fake_sleep, tick_clock) -> None:
    statuses = iter([503, 503, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(statuses), json={"ok": True})

    sleep, slept = fake_sleep
    with client(handler, sleep=sleep, clock=tick_clock) as c:
        assert c.get("https://data.sec.gov/x.json").status_code == 200
    assert slept == [1.0, 2.0]


def test_honours_retry_after(fake_sleep, tick_clock) -> None:
    statuses = iter([429, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(statuses), headers={"retry-after": "7"}, json={})

    sleep, slept = fake_sleep
    with client(handler, sleep=sleep, clock=tick_clock) as c:
        c.get("https://data.sec.gov/x.json")
    assert slept == [7.0]


def test_gives_up_after_max_retries(fake_sleep, tick_clock) -> None:
    sleep, slept = fake_sleep
    with (
        client(lambda r: httpx.Response(500), sleep=sleep, clock=tick_clock, max_retries=2) as c,
        pytest.raises(httpx.HTTPStatusError),
    ):
        c.get("https://data.sec.gov/x.json")
    assert slept == [1.0, 2.0]  # 3 attempts, 2 waits


def test_rate_limits_same_host(fake_sleep) -> None:
    now = 0.0
    sleep, slept = fake_sleep
    with client(
        lambda r: httpx.Response(200, json={}), sleep=sleep, clock=lambda: now, min_interval=0.11
    ) as c:
        c.get("https://data.sec.gov/a.json")
        c.get("https://data.sec.gov/b.json")
        c.get("https://example.org/c.json")  # different host: no wait
    assert slept == [pytest.approx(0.11)]


def test_cache_serves_second_request(tmp_path, fake_sleep, tick_clock) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        return httpx.Response(200, json={"n": len(calls)})

    sleep, _ = fake_sleep
    with client(handler, sleep=sleep, clock=tick_clock, cache_dir=tmp_path / "cache") as c:
        first = c.get("https://data.sec.gov/x.json", params={"cik": 320193})
        second = c.get("https://data.sec.gov/x.json", params={"cik": 320193})

    assert len(calls) == 1
    assert first.from_cache is False and second.from_cache is True
    assert second.content == first.content
