"""Inspect counts/IDs without printing payloads; replay one validated record explicitly."""

import argparse
import asyncio
import json

from redis.asyncio import Redis

from oriflux.config import get_settings
from oriflux.models.api_metrics import ApiMinuteRow
from oriflux.models.events import EnrichedEvent
from oriflux.storage.redis_stream import API_METRICS_STREAM, EVENTS_STREAM


async def run(stream: str, replay_id: str | None) -> None:
    client = Redis.from_url(get_settings().redis_url)
    dead = stream + ":dead"
    try:
        if replay_id:
            rows = await client.xrange(dead, min=replay_id, max=replay_id)
            if len(rows) != 1:
                raise ValueError("dead-letter ID not found")
            payload = rows[0][1][b"payload"]
            model = EnrichedEvent if stream == EVENTS_STREAM else ApiMinuteRow
            model.model_validate_json(payload)
            # Moving (not copying) within the shared capacity preserves the cap.
            moved = await client.eval(
                "local row = redis.call('XRANGE', KEYS[1], ARGV[1], ARGV[1]); "
                "if #row == 0 then return 0 end; "
                "redis.call('XADD', KEYS[2], '*', 'payload', ARGV[2]); "
                "redis.call('XDEL', KEYS[1], ARGV[1]); return 1",
                2,
                dead,
                stream,
                replay_id,
                payload.decode(),
            )
            print(json.dumps({"replayed": bool(moved), "id": replay_id}))
        else:
            rows = await client.xrange(dead, count=20)
            print(
                json.dumps(
                    {
                        "stream": stream,
                        "queued": await client.xlen(stream),
                        "dead": await client.xlen(dead),
                        "first_ids": [row[0].decode() for row in rows],
                    }
                )
            )
    finally:
        await client.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stream", choices=[EVENTS_STREAM, API_METRICS_STREAM])
    parser.add_argument(
        "--replay-id", help="requeue one ID after fixing the cause; no payload printed"
    )
    args = parser.parse_args()
    asyncio.run(run(args.stream, args.replay_id))
