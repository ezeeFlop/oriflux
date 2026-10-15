"""Redis Streams buffers between ingest and the ClickHouse batchers."""

from redis.asyncio import Redis

from oriflux.models.api_metrics import ApiMinuteRow
from oriflux.models.events import EnrichedEvent

EVENTS_STREAM = "oriflux:events"
CONSUMER_GROUP = "batcher"

API_METRICS_STREAM = "oriflux:api_metrics"
API_CONSUMER_GROUP = "api-batcher"

# Hard live + dead-letter capacity; accepted entries are never trimmed.
# Events: at 500 evt/s this is > 30 min of headroom.
_STREAM_MAXLEN = 1_000_000
# api_minutely rows are ~500 B each and arrive at ~50k/day in prod: 1M rows
# is ~500 MB — enough to OOM a 512 MB Redis (incident 2026-08-23). 250k rows
# (~125 MB) is still > 4 days of backlog for a stalled batcher.
_API_STREAM_MAXLEN = 250_000


class BufferFull(Exception):
    """Backpressure: the caller must retry; no accepted event is discarded."""


async def _publish(redis: Redis, stream: str, payloads: list[str], capacity: int) -> None:
    if not payloads:
        return
    # Capacity check and all appends execute atomically, without a retry storm
    # when producers and the batcher's XDEL operate on the same stream.
    result = await redis.eval(  # type: ignore[misc]
        """
        local count = #ARGV - 1
        local used = redis.call('XLEN', KEYS[1]) + redis.call('XLEN', KEYS[2])
        if used + count > tonumber(ARGV[1]) then
            return 0
        end
        for i = 2, #ARGV do
            redis.call('XADD', KEYS[1], '*', 'payload', ARGV[i])
        end
        return 1
        """,
        2,
        stream,
        stream + ":dead",
        str(capacity),
        *payloads,
    )
    if not result:
        raise BufferFull("ingestion backlog full; retry later")


async def publish_event(redis: Redis, event: EnrichedEvent) -> None:
    await _publish(redis, EVENTS_STREAM, [event.model_dump_json()], _STREAM_MAXLEN)


async def publish_api_rows(redis: Redis, rows: list[ApiMinuteRow]) -> None:
    await _publish(
        redis, API_METRICS_STREAM, [row.model_dump_json() for row in rows], _API_STREAM_MAXLEN
    )
