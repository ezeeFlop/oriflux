"""Seam: bounded analytical concurrency. One dashboard screen fires ~25
queries at once: they wait for a slot instead of being refused (a refused
widget stayed a skeleton forever), while ClickHouse still never sees more
than `query_max_concurrent` of them and the queue itself stays bounded."""

import asyncio
import threading
import time
from typing import Any

import httpx

from oriflux.api.deps import require_read_org
from oriflux.api.main import create_app
from oriflux.config import Settings

QUERY = {
    "metric": "visitors",
    "dimensions": ["page"],
    "period": {"start": "2026-11-22T00:00:00Z", "end": "2026-11-29T00:00:00Z"},
}


class SlowExecutor:
    def __init__(self, delay_s: float) -> None:
        self.delay_s = delay_s
        self.running = 0
        self.peak = 0
        self._lock = threading.Lock()

    def execute(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        with self._lock:
            self.running += 1
            self.peak = max(self.peak, self.running)
        time.sleep(self.delay_s)
        with self._lock:
            self.running -= 1
        return [{"value": 1}]


async def _burst(executor: SlowExecutor, settings: Settings, size: int) -> list[httpx.Response]:
    app = create_app(executor=executor, settings=settings)
    app.dependency_overrides[require_read_org] = lambda: "org"
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        return await asyncio.gather(
            *[client.post("/api/v1/query", json=QUERY) for _ in range(size)]
        )


async def test_a_dashboard_burst_is_queued_not_refused() -> None:
    executor = SlowExecutor(0.02)
    responses = await _burst(executor, Settings(query_max_concurrent=4), 25)
    assert [r.status_code for r in responses] == [200] * 25
    assert executor.peak <= 4


async def test_the_queue_is_bounded() -> None:
    settings = Settings(query_max_concurrent=1, query_max_queued=2)
    responses = await _burst(SlowExecutor(0.05), settings, 6)
    statuses = sorted(r.status_code for r in responses)
    assert statuses == [200, 200, 200, 429, 429, 429]
    refused = next(r for r in responses if r.status_code == 429)
    assert refused.headers["retry-after"] == "1"


async def test_a_queued_query_gives_up_after_the_timeout() -> None:
    settings = Settings(query_max_concurrent=1, query_queue_timeout_s=0.02)
    executor = SlowExecutor(0.2)
    responses = await _burst(executor, settings, 2)
    assert sorted(r.status_code for r in responses) == [200, 429]


async def test_a_timed_out_query_does_not_leak_its_slot() -> None:
    settings = Settings(query_max_concurrent=1, query_queue_timeout_s=0.02)
    app = create_app(executor=SlowExecutor(0.1), settings=settings)
    app.dependency_overrides[require_read_org] = lambda: "org"
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        await asyncio.gather(*[client.post("/api/v1/query", json=QUERY) for _ in range(3)])
        after = await client.post("/api/v1/query", json=QUERY)
    assert after.status_code == 200
