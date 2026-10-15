"""Seam: the batcher — Redis Streams consumer group → ClickHouse sink.

At-least-once contract (PRD §8.3): XACK happens ONLY after the sink insert
commits. A batcher that dies between insert and ack must re-deliver the same
events (same UUIDs) on restart; deduplication then happens in ClickHouse on
the event UUID (integration-tested). Uses fakeredis for real stream
semantics and a fake sink at the storage boundary.
"""

from datetime import UTC, datetime

import pytest
from fakeredis import FakeAsyncRedis

from oriflux.models.events import EnrichedEvent, PageviewIn
from oriflux.storage.redis_stream import EVENTS_STREAM, publish_event
from oriflux.workers.batcher import Batcher


def make_event() -> EnrichedEvent:
    wire = PageviewIn.model_validate({"type": "pageview", "url": "https://a.io/"})
    return EnrichedEvent.from_pageview(
        wire,
        org_id="org-dev",
        project_id="proj-dev",
        timestamp=datetime(2026, 7, 10, 12, 0, tzinfo=UTC),
    )


class RecordingSink:
    def __init__(self) -> None:
        self.batches: list[list[EnrichedEvent]] = []

    def insert(self, events: list[EnrichedEvent]) -> None:
        self.batches.append(events)


class FailingSink:
    def insert(self, events: list[EnrichedEvent]) -> None:
        raise ConnectionError("clickhouse is down")


@pytest.fixture
def redis() -> FakeAsyncRedis:
    return FakeAsyncRedis()


async def pending_count(redis: FakeAsyncRedis) -> int:
    info = await redis.xpending(EVENTS_STREAM, "batcher")
    return int(info["pending"])


class TestAckAfterInsert:
    async def test_consumed_events_are_inserted_then_acked(self, redis: FakeAsyncRedis) -> None:
        event = make_event()
        await publish_event(redis, event)
        sink = RecordingSink()
        batcher = Batcher(redis, sink, consumer="c1")

        processed = await batcher.run_once()

        assert processed == 1
        assert [e.event_id for e in sink.batches[0]] == [event.event_id]
        assert await pending_count(redis) == 0

    async def test_failed_insert_leaves_events_pending_and_unacked(
        self, redis: FakeAsyncRedis
    ) -> None:
        await publish_event(redis, make_event())
        batcher = Batcher(redis, FailingSink(), consumer="c1")

        with pytest.raises(ConnectionError):
            await batcher.run_once()

        assert await pending_count(redis) == 1

    async def test_restart_after_crash_redelivers_the_same_event_uuid(
        self, redis: FakeAsyncRedis
    ) -> None:
        event = make_event()
        await publish_event(redis, event)
        crashing = Batcher(redis, FailingSink(), consumer="c1")
        with pytest.raises(ConnectionError):
            await crashing.run_once()

        # same consumer name restarts with a working sink
        sink = RecordingSink()
        recovered = Batcher(redis, sink, consumer="c1")
        processed = await recovered.run_once()

        assert processed == 1
        assert [e.event_id for e in sink.batches[0]] == [event.event_id]
        assert await pending_count(redis) == 0

    async def test_run_once_with_empty_stream_processes_nothing(
        self, redis: FakeAsyncRedis
    ) -> None:
        batcher = Batcher(redis, RecordingSink(), consumer="c1")
        assert await batcher.run_once() == 0


class TestOrphanedPendingEntries:
    """Prod incident 2026-08-23: consumer names are hostnames, so every
    container restart is a NEW consumer. Entries left pending on a previous
    consumer (delivered, never acked — a hung insert, a kill) were never
    re-delivered: the restart only drained its OWN pending list (id "0").
    They must be claimed from dead consumers, and dead consumers pruned.
    """

    async def test_pending_entries_of_a_dead_consumer_are_claimed_and_inserted(
        self, redis: FakeAsyncRedis
    ) -> None:
        event = make_event()
        await publish_event(redis, event)
        dead = Batcher(redis, FailingSink(), consumer="old-host")
        with pytest.raises(ConnectionError):
            await dead.run_once()
        assert await pending_count(redis) == 1

        sink = RecordingSink()
        fresh = Batcher(redis, sink, consumer="new-host", claim_idle_ms=0)
        processed = await fresh.run_once()

        assert processed == 1
        assert [e.event_id for e in sink.batches[0]] == [event.event_id]
        assert await pending_count(redis) == 0

    async def test_recently_active_consumers_keep_their_pending_entries(
        self, redis: FakeAsyncRedis
    ) -> None:
        await publish_event(redis, make_event())
        busy = Batcher(redis, FailingSink(), consumer="busy-host")
        with pytest.raises(ConnectionError):
            await busy.run_once()

        other = Batcher(redis, RecordingSink(), consumer="other", claim_idle_ms=60_000)
        assert await other.run_once() == 0
        assert await pending_count(redis) == 1

    async def test_idle_consumers_without_pending_entries_are_pruned(
        self, redis: FakeAsyncRedis
    ) -> None:
        await publish_event(redis, make_event())
        await Batcher(redis, RecordingSink(), consumer="old-host").run_once()

        fresh = Batcher(redis, RecordingSink(), consumer="new-host", claim_idle_ms=0)
        await fresh.run_once()

        names = {c["name"] for c in await redis.xinfo_consumers(EVENTS_STREAM, "batcher")}
        assert b"old-host" not in names
        assert b"new-host" in names


async def test_upgrade_prunes_only_committed_history_and_preserves_pending_and_new(redis):
    events = [make_event() for _ in range(4)]
    for event in events:
        await publish_event(redis, event)
    await redis.xgroup_create(EVENTS_STREAM, "batcher", id="0")
    delivered = await redis.xreadgroup("batcher", "old", {EVENTS_STREAM: ">"}, count=3)
    ids = [row[0] for row in delivered[0][1]]
    await redis.xack(EVENTS_STREAM, "batcher", *ids[:2])  # old version retained these
    with pytest.raises(ConnectionError):
        await Batcher(redis, FailingSink(), consumer="new", claim_idle_ms=0).run_once()
    remaining = await redis.xrange(EVENTS_STREAM)
    assert len(remaining) == 2
    assert remaining[0][0] == ids[2]
    assert await pending_count(redis) == 1
    sink = RecordingSink()
    batcher = Batcher(redis, sink, consumer="new")
    assert await batcher.run_once() == 1
    assert await batcher.run_once() == 1
    assert [e.event_id for batch in sink.batches for e in batch] == [
        events[2].event_id,
        events[3].event_id,
    ]


async def test_upgrade_pruning_refuses_streams_with_another_delivery_group(redis):
    for _ in range(3):
        await publish_event(redis, make_event())
    await redis.xgroup_create(EVENTS_STREAM, "batcher", id="$")
    await redis.xgroup_create(EVENTS_STREAM, "other", id="0")
    batcher = Batcher(redis, RecordingSink(), consumer="new")
    await batcher._prune_committed_history()
    assert await redis.xlen(EVENTS_STREAM) == 3


async def test_upgrade_releases_capacity_occupied_by_acknowledged_history(redis):
    from oriflux.storage.redis_stream import BufferFull, _publish

    for _ in range(3):
        await _publish(redis, EVENTS_STREAM, [make_event().model_dump_json()], 3)
    await redis.xgroup_create(EVENTS_STREAM, "batcher", id="0")
    delivered = await redis.xreadgroup("batcher", "old", {EVENTS_STREAM: ">"}, count=3)
    await redis.xack(EVENTS_STREAM, "batcher", *[row[0] for row in delivered[0][1]])
    with pytest.raises(BufferFull):
        await _publish(redis, EVENTS_STREAM, [make_event().model_dump_json()], 3)
    assert await Batcher(redis, RecordingSink(), consumer="new").run_once() == 0
    assert await redis.xlen(EVENTS_STREAM) == 1  # conservative retained boundary
    await _publish(redis, EVENTS_STREAM, [make_event().model_dump_json()], 3)


class TestLiveness:
    """A batcher hung inside a ClickHouse insert logs nothing and consumes
    nothing (prod 2026-08-21 → 23: 2 days frozen, Redis OOM). Its last tick
    must be observable so /healthz can fail and Swarm restarts the task.
    """

    async def test_run_once_records_a_tick(self, redis: FakeAsyncRedis) -> None:
        batcher = Batcher(redis, RecordingSink(), consumer="c1")
        assert batcher.last_tick is None
        await batcher.run_once()
        assert batcher.last_tick is not None
        assert batcher.is_alive(max_idle_s=60)

    async def test_stale_tick_is_not_alive(self, redis: FakeAsyncRedis) -> None:
        batcher = Batcher(redis, RecordingSink(), consumer="c1")
        await batcher.run_once()
        assert not batcher.is_alive(max_idle_s=-1)
