"""oriflux_workers — background processing entrypoint.

Runs the Redis Streams → ClickHouse batchers as asyncio tasks (they are
continuous consumers) next to a minimal FastAPI app so /healthz responds
like on the other services. Periodic jobs — GeoIP refresh, alert
evaluation, and the phase-2 workloads — live in the Celery app
(oriflux.workers.celery_app), launched as a sibling process by the
service entrypoint (issue #16).
"""

import asyncio
import socket
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from redis.asyncio import Redis

from oriflux.config import get_settings
from oriflux.logs import setup_logging
from oriflux.models.api_metrics import ApiMinuteRow
from oriflux.storage.clickhouse import (
    ApiMinutelySink,
    ClickHouseSink,
    ensure_schema,
    wait_for_clickhouse,
)
from oriflux.storage.redis_stream import API_CONSUMER_GROUP, API_METRICS_STREAM
from oriflux.workers.batcher import Batcher


def create_app() -> FastAPI:
    setup_logging()
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # A separate ClickHouse client PER batcher: clickhouse_connect clients
        # are not thread-safe (one session each), and the two batchers run as
        # concurrent tasks that each offload their insert to a thread. Sharing
        # one client makes ClickHouse reject the overlapping inserts with
        # "concurrent queries within the same session", dropping the batch.
        events_clickhouse = await asyncio.to_thread(wait_for_clickhouse, settings)
        await asyncio.to_thread(ensure_schema, events_clickhouse)
        api_clickhouse = await asyncio.to_thread(wait_for_clickhouse, settings)
        redis = Redis.from_url(settings.redis_url)
        app.state.redis = redis
        app.state.started_at = time.monotonic()
        events_batcher = Batcher(
            redis,
            ClickHouseSink(events_clickhouse),
            consumer=socket.gethostname(),
            batch_size=settings.batch_size,
            block_ms=settings.batch_block_ms,
        )
        api_batcher = Batcher(
            redis,
            ApiMinutelySink(api_clickhouse),
            consumer=socket.gethostname(),
            batch_size=settings.batch_size,
            block_ms=settings.batch_block_ms,
            stream=API_METRICS_STREAM,
            group=API_CONSUMER_GROUP,
            model=ApiMinuteRow,
        )
        app.state.batchers = [events_batcher, api_batcher]
        tasks = [
            asyncio.create_task(events_batcher.run_forever()),
            asyncio.create_task(api_batcher.run_forever()),
        ]
        yield
        for task in tasks:
            task.cancel()
        await redis.aclose()
        events_clickhouse.close()
        api_clickhouse.close()

    app = FastAPI(title="oriflux_workers", lifespan=lifespan)
    from oriflux.version import register_version

    register_version(app)

    app.state.batchers = []

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        # Liveness, not just "the HTTP loop is up": a batcher hung in a
        # ClickHouse insert stops ticking; failing here makes Swarm restart
        # the task instead of letting the stream grow until Redis OOMs.
        frozen = [
            b for b in app.state.batchers if not b.is_alive(max_idle_s=settings.batch_stall_s)
        ]
        if frozen:
            raise HTTPException(status_code=503, detail=f"{len(frozen)} batcher(s) frozen")
        redis = getattr(app.state, "redis", None)
        if (
            redis is not None
            and time.monotonic() - app.state.started_at > 720
            and not await redis.exists("oriflux:health:alerts")
        ):
            raise HTTPException(status_code=503, detail="alert evaluation heartbeat expired")
        return {"status": "ok"}

    return app


app = create_app()
