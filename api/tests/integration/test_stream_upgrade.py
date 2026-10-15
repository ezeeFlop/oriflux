"""Migration from old XACK-only buffers on a real Redis server."""

import uuid

import pytest

from oriflux.storage.redis_stream import BufferFull, _publish
from oriflux.workers.batcher import Batcher

pytestmark = pytest.mark.integration


async def test_committed_history_cleanup_preserves_pending_and_undelivered(redis):
    stream = "oriflux:upgrade-test:" + uuid.uuid4().hex
    group = "upgrade-test"

    class UnusedSink:
        def insert(self, records):
            raise AssertionError("cleanup must not reinsert committed records")

    try:
        await _publish(redis, stream, ["old-acked", "old-pending", "new"], 3)
        await redis.xgroup_create(stream, group, id="0")
        rows = await redis.xreadgroup(group, "old", {stream: ">"}, count=2)
        acked, pending = [row[0] for row in rows[0][1]]
        await redis.xack(stream, group, acked)
        with pytest.raises(BufferFull):
            await _publish(redis, stream, ["next"], 3)
        await Batcher(
            redis, UnusedSink(), consumer="new", stream=stream, group=group
        )._prune_committed_history()
        remaining = await redis.xrange(stream)
        assert [fields[b"payload"] for _, fields in remaining] == [b"old-pending", b"new"]
        assert remaining[0][0] == pending
        assert (await redis.xpending(stream, group))["pending"] == 1
        await _publish(redis, stream, ["next"], 3)
    finally:
        await redis.delete(stream)
