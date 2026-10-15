"""Real ClickHouse checks for replay, ordering and historical aggregates."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from oriflux.models.events import EnrichedEvent
from oriflux.query.engine import build_query
from oriflux.query.models import QueryRequest
from oriflux.storage.clickhouse import ClickHouseExecutor, ClickHouseSink, ensure_schema, get_client

pytestmark = pytest.mark.integration


def query(client, org, **payload):
    request = QueryRequest.model_validate(payload)
    sql, params = build_query(request, org_id=org)
    return ClickHouseExecutor(client).execute(sql, params)


def test_mrr_replay_out_of_order_and_same_second_deletion(settings, tenant):
    client = get_client(settings)
    ensure_schema(client)
    now = datetime.now(tz=UTC).replace(microsecond=0)

    def event(value, timestamp, terminal=False):
        return EnrichedEvent(
            event_id=uuid.uuid4(),
            org_id=tenant.org_id,
            project_id=tenant.project_id,
            source_type="api",
            event_name="mrr_snapshot",
            timestamp=timestamp,
            visitor_hash="",
            session_id="",
            value=value,
            props={"subscription": "sub-test", "currency": "eur", "terminal": terminal},
        )

    old = event(19, now - timedelta(days=1))
    new = event(29, now)
    sink = ClickHouseSink(client)
    sink.insert([new, old, new])
    payload = dict(
        metric="mrr",
        dimensions=["currency"],
        period={"start": now - timedelta(days=2), "end": now + timedelta(seconds=1)},
    )
    assert query(client, tenant.org_id, **payload)[0]["value"] == 29
    sink.insert([event(0, now, terminal=True)])
    assert query(client, tenant.org_id, **payload)[0]["value"] == 0
    client.command("OPTIMIZE TABLE subscription_state_v2 FINAL")
    assert query(client, tenant.org_id, **payload)[0]["value"] == 0


def test_mrr_refuses_ambiguous_nonterminal_updates(settings, tenant):
    client = get_client(settings)
    ensure_schema(client)
    now = datetime.now(tz=UTC).replace(microsecond=0)
    rows = [
        EnrichedEvent(
            event_id=uuid.uuid4(),
            org_id=tenant.org_id,
            project_id=tenant.project_id,
            source_type="api",
            event_name="mrr_snapshot",
            timestamp=now,
            visitor_hash="",
            session_id="",
            value=value,
            props={"subscription": "ambiguous", "currency": "eur"},
        )
        for value in (19, 29)
    ]
    ClickHouseSink(client).insert(rows)
    with pytest.raises(Exception, match="Ambiguous subscription"):
        query(
            client,
            tenant.org_id,
            metric="mrr",
            dimensions=["currency"],
            period={"start": now - timedelta(days=1), "end": now + timedelta(seconds=1)},
        )


def test_archive_replacement_and_org_isolation(settings, tenants):
    a, b = tenants
    client = get_client(settings)
    ensure_schema(client)
    now = datetime.now(tz=UTC)
    day = (now - timedelta(days=800)).date()
    columns = ["day", "org_id", "project_id", "metric", "currency", "value", "refreshed_at"]
    client.insert(
        "daily_rollups",
        [
            [day, a.org_id, a.project_id, "pageviews", "", 10, now],
            [day, a.org_id, a.project_id, "pageviews", "", 20, now + timedelta(seconds=1)],
            [day, b.org_id, b.project_id, "pageviews", "", 999, now],
        ],
        column_names=columns,
    )
    start = datetime.combine(day, datetime.min.time(), tzinfo=UTC)
    assert (
        query(
            client,
            a.org_id,
            metric="pageviews",
            resolution="daily",
            period={"start": start, "end": start + timedelta(days=1)},
        )[0]["value"]
        == 20
    )


@pytest.mark.asyncio
async def test_rollup_worker_rebuilds_nonempty_and_disappeared_groups(settings, tenant):
    from oriflux.db import create_engine, create_session_factory
    from oriflux.workers.rollups import rebuild_daily_rollups

    client = get_client(settings)
    ensure_schema(client)
    now = datetime.now(tz=UTC)
    yesterday = now.replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=1)
    ClickHouseSink(client).insert(
        [
            EnrichedEvent(
                event_id=uuid.uuid4(),
                org_id=tenant.org_id,
                project_id=tenant.project_id,
                source_type="web",
                event_name="pageview",
                timestamp=yesterday,
                visitor_hash="",
                session_id="",
            )
        ]
    )
    # A previously archived group no longer present in raw data must be zeroed.
    client.insert(
        "daily_rollups",
        [
            [
                yesterday.date(),
                tenant.org_id,
                tenant.project_id,
                "custom_events",
                "",
                99,
                now - timedelta(seconds=1),
            ]
        ],
        column_names=["day", "org_id", "project_id", "metric", "currency", "value", "refreshed_at"],
    )
    engine = create_engine(settings)
    try:
        assert await rebuild_daily_rollups(create_session_factory(engine), client, now=now) >= 2
        # Rebuilding twice replaces the daily total; it never adds it twice.
        await rebuild_daily_rollups(
            create_session_factory(engine), client, now=now + timedelta(seconds=1)
        )
    finally:
        await engine.dispose()
    start = yesterday.replace(hour=0)
    for metric, expected in [("pageviews", 1), ("custom_events", 0)]:
        result = query(
            client,
            tenant.org_id,
            metric=metric,
            resolution="daily",
            granularity="day",
            period={"start": start, "end": start + timedelta(days=1)},
        )
        assert len(result) == 1
        assert result[0]["value"] == expected
