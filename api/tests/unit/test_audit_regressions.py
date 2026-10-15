"""Regression seams for the October audit: hostile input and recovery paths."""

import asyncio
import socket
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fakeredis import FakeAsyncRedis
from pydantic import ValidationError
from sqlalchemy import select
from starlette.requests import Request

from oriflux.alerting.evaluator import Evaluator
from oriflux.config import Settings
from oriflux.connectors.revenue import map_lemonsqueezy_event, map_stripe_event
from oriflux.db.models import AlertEvent, ApiKey
from oriflux.ingest.main import create_app
from oriflux.models.api_metrics import ApiMetricEntryIn, ApiMetricsIn
from oriflux.models.events import CustomEventIn
from oriflux.query.engine import build_query
from oriflux.query.models import QueryRequest
from oriflux.ratelimit import RateLimited, RateLimiter
from oriflux.security.csv import safe_csv_rows
from oriflux.security.network import client_ip
from oriflux.security.ssrf import post_public_json
from oriflux.storage.redis_stream import EVENTS_STREAM, BufferFull, _publish, publish_event
from oriflux.workers.batcher import Batcher
from tests.unit.conftest import login
from tests.unit.test_alerting import RecordingNotifier, ScriptedExecutor, seed_rule
from tests.unit.test_auth_and_admin import create_org_chain
from tests.unit.test_batcher import RecordingSink, make_event

PERIOD = {"start": "2026-07-01T00:00:00Z", "end": "2026-07-08T00:00:00Z"}


@pytest.mark.parametrize(
    "change",
    [
        {"count": 2**64},
        {"bytes_in": 2**64},
        {"latency_ms": {"NaN": 1}},
        {"latency_ms": {"Infinity": 1}},
        {"latency_ms": {"-1": 1}},
        {"latency_ms": {"1": 2**64}},
    ],
)
def test_metrics_reject_unrepresentable_rows(change):
    with pytest.raises(ValidationError):
        ApiMetricEntryIn.model_validate(
            {
                "endpoint": "/x",
                "method": "GET",
                "status_code": 200,
                "count": 1,
                **change,
            }
        )


@pytest.mark.parametrize("timestamp", ["2026-01-01", "9999-01-01T00:00:00Z"])
def test_metric_timestamp_is_aware_and_in_database_range(timestamp):
    with pytest.raises(ValidationError):
        ApiMetricsIn(window_start=timestamp, entries=[])


def test_public_event_cannot_write_accounting_state():
    with pytest.raises(ValidationError):
        CustomEventIn(type="event", name="mrr_snapshot", url="https://example.com")


async def test_backpressure_is_atomic_and_keeps_every_accepted_message():
    redis = FakeAsyncRedis()
    results = await asyncio.gather(
        *(_publish(redis, "test:capacity", [str(i)], 10) for i in range(30)), return_exceptions=True
    )
    assert sum(result is None for result in results) == 10
    assert sum(isinstance(result, BufferFull) for result in results) == 20
    assert await redis.xlen("test:capacity") == 10
    before = await redis.xrange("test:capacity")
    with pytest.raises(BufferFull):
        await _publish(redis, "test:capacity", ["never accepted"], 10)
    assert await redis.xrange("test:capacity") == before
    await redis.aclose()


async def test_poison_message_is_quarantined_and_healthy_events_continue():
    redis = FakeAsyncRedis()
    await redis.xadd(EVENTS_STREAM, {"payload": "not-json"})
    event = make_event()
    await publish_event(redis, event)
    sink = RecordingSink()
    batcher = Batcher(redis, sink, consumer="test")
    assert await batcher.run_once() == 1
    assert sink.batches[0][0].event_id == event.event_id
    assert await redis.xlen(EVENTS_STREAM) == 0
    assert await redis.xlen(EVENTS_STREAM + ":dead") == 1
    assert (await redis.xpending(EVENTS_STREAM, "batcher"))["pending"] == 0


async def test_ingest_rejects_oversized_chunked_body_before_parsing(db_sessionmaker):
    app = create_app(
        redis=FakeAsyncRedis(),
        session_factory=db_sessionmaker,
        settings=Settings(request_max_bytes=100),
    )

    async def chunks():
        yield b"a" * 60
        yield b"b" * 60

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://ingest") as c:
        response = await c.post("/api/v1/api-metrics", content=chunks())
    assert response.status_code == 413


@pytest.mark.parametrize(
    "peer,forwarded,expected",
    [
        ("8.8.8.8", "1.1.1.1", "8.8.8.8"),
        ("10.0.0.2", "6.6.6.6, 1.1.1.1", "1.1.1.1"),
        ("10.0.0.2", "1.1.1.1, 192.168.1.9", "192.168.1.9"),
        ("10.0.0.2", "malformed", "10.0.0.2"),
    ],
)
def test_only_explicit_proxy_hops_are_trusted(peer, forwarded, expected):
    class App:
        class state:
            settings = Settings(trusted_proxy_cidrs="10.0.0.2/32")

    request = Request(
        {
            "type": "http",
            "app": App(),
            "client": (peer, 123),
            "headers": [(b"x-forwarded-for", forwarded.encode())],
        }
    )
    assert client_ip(request) == expected


async def test_ingest_and_query_rate_buckets_are_independent():
    redis = FakeAsyncRedis()
    ingest = RateLimiter(redis, per_key=1, per_ip=1)
    query = RateLimiter(redis, per_key=1, per_ip=1, namespace="query")
    await ingest.check_ip("1.1.1.1")
    with pytest.raises(RateLimited):
        await ingest.check_ip("1.1.1.1")
    await query.check_ip("1.1.1.1")


def test_paid_invoice_identity_and_timestamp_survive_distinct_notifications():
    payload = {
        "id": "evt1",
        "created": 1783670400,
        "type": "invoice.paid",
        "data": {
            "object": {
                "id": "in_1",
                "created": 1783500000,
                "currency": "jpy",
                "amount_paid": 1234,
                "status_transitions": {"paid_at": 1783600000},
            }
        },
    }
    first = map_stripe_event(payload)
    second = map_stripe_event({**payload, "id": "evt2", "created": 1783770400})
    assert first == second
    assert first.amount == 1234
    assert first.name == "revenue_payment"


def test_annual_subscription_quantity_and_cancellation_are_state_not_cash():
    payload = {
        "id": "evt1",
        "created": 1783670400,
        "type": "customer.subscription.created",
        "data": {
            "object": {
                "id": "sub1",
                "status": "active",
                "items": {
                    "data": [
                        {
                            "quantity": 3,
                            "price": {
                                "currency": "eur",
                                "unit_amount": 12000,
                                "recurring": {"interval": "year", "interval_count": 1},
                            },
                        }
                    ]
                },
            }
        },
    }
    state = map_stripe_event(payload)
    assert state.name == "mrr_snapshot" and state.amount == 30
    deleted = map_stripe_event({**payload, "id": "evt2", "type": "customer.subscription.deleted"})
    assert deleted.amount == 0


def test_lemon_initial_order_and_invoice_count_only_once():
    def event(kind, resource, reason=None):
        return {
            "meta": {"event_name": kind},
            "data": {
                "id": "1",
                "type": resource,
                "attributes": {
                    "created_at": "2026-07-10T00:00:00Z",
                    "total": 1900,
                    "currency": "EUR",
                    "billing_reason": reason,
                },
            },
        }

    assert map_lemonsqueezy_event(event("order_created", "orders")).amount == 19
    assert (
        map_lemonsqueezy_event(
            event("subscription_payment_success", "subscription-invoices", "initial")
        )
        is None
    )
    assert (
        map_lemonsqueezy_event(
            event("subscription_payment_success", "subscription-invoices", "renewal")
        ).amount
        == 19
    )


async def test_scoped_key_context_query_operations_and_expiration(
    api_client, db_sessionmaker, fake_executor
):
    owner = await login(api_client)
    org, project, _ = await create_org_chain(api_client, owner)
    other = (
        await api_client.post(
            f"/api/v1/orgs/{org}/projects", json={"slug": "other", "name": "Other"}, headers=owner
        )
    ).json()["id"]
    issued = (
        await api_client.post(
            f"/api/v1/orgs/{org}/keys",
            headers=owner,
            json={
                "name": "agent",
                "project_id": project,
                "expires_in_days": 1,
                "allowed_operations": ["query_metrics"],
            },
        )
    ).json()
    headers = {"Authorization": f"Bearer {issued['key']}"}
    context = await api_client.get("/api/v1/context", headers=headers)
    assert context.status_code == 200
    projects = (await api_client.get("/api/v1/projects", headers=headers)).json()
    assert [p["id"] for p in projects] == [project]
    query = await api_client.post(
        "/api/v1/query",
        headers=headers,
        json={
            "metric": "pageviews",
            "period": PERIOD,
            "filters": [{"dimension": "project_id", "op": "eq", "value": other}],
        },
    )
    assert query.status_code == 200
    sql, params = fake_executor.calls[-1]
    assert "project_id = {authorized_project:String}" in sql
    assert params["authorized_project"] == project
    assert (
        await api_client.post(
            "/api/v1/overview", headers=headers, json={"project": "audigeo", "period": PERIOD}
        )
    ).status_code == 403
    async with db_sessionmaker() as session:
        key = await session.get(ApiKey, uuid.UUID(issued["id"]))
        key.expires_at = datetime.now(tz=UTC) - timedelta(seconds=1)
        await session.commit()
    assert (await api_client.get("/api/v1/context", headers=headers)).status_code == 401


async def test_last_owner_cannot_be_demoted_or_removed(api_client):
    owner = await login(api_client)
    org, _, _ = await create_org_chain(api_client, owner)
    me = (await api_client.get("/api/v1/me", headers=owner)).json()
    demote = await api_client.post(
        f"/api/v1/orgs/{org}/members", headers=owner, json={"email": me["email"], "role": "viewer"}
    )
    assert demote.status_code == 409
    remove = await api_client.delete(f"/api/v1/orgs/{org}/members/{me['id']}", headers=owner)
    assert remove.status_code == 409


async def test_mcp_requires_authentication_before_initialization(api_client):
    response = await api_client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
        headers={"Accept": "application/json, text/event-stream"},
    )
    assert response.status_code == 401
    assert "mcp-session-id" not in response.headers


async def test_notification_committed_before_crash_is_replayed(db_sessionmaker):
    rule = await seed_rule(db_sessionmaker)
    now = datetime.now(tz=UTC)
    async with db_sessionmaker() as session:
        session.add(AlertEvent(rule_id=rule.id, org_id=rule.org_id, value=5, fired_at=now))
        await session.commit()  # simulated crash before sending
    notifier = RecordingNotifier()
    evaluator = Evaluator(db_sessionmaker, ScriptedExecutor(), notifier)
    await evaluator.deliver_pending(now=now, deadline=time.monotonic() + 10)
    await evaluator.deliver_pending(now=now, deadline=time.monotonic() + 10)
    assert [kind for kind, _ in notifier.messages] == ["firing"]
    async with db_sessionmaker() as session:
        event = await session.scalar(select(AlertEvent))
        assert event.firing_notified_at is not None


def test_csv_control_characters_and_formulas_are_inert():
    values = ["=1+1", " +SUM(A1)", "@SUM(A1)", "\tplain", "\nformula", "safe", 12]
    rows = safe_csv_rows([{"value": value} for value in values])
    assert [row["value"] for row in rows] == ["'" + v for v in values[:5]] + ["safe", 12]


def test_webhook_connection_is_pinned_and_redirects_are_rejected(monkeypatch):
    calls = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("8.8.8.8", 443))])

    class Response:
        status = 302

        def close(self):
            pass

    class Pool:
        def __init__(self, host, **kwargs):
            assert host == "8.8.8.8"
            assert kwargs["server_hostname"] == "hooks.example"
            assert kwargs["assert_hostname"] == "hooks.example"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def request(self, *args, **kwargs):
            calls.append(kwargs)
            return Response()

    monkeypatch.setattr("urllib3.HTTPSConnectionPool", Pool)
    with pytest.raises(ValueError, match="302"):
        post_public_json("https://hooks.example/secret", {"text": "test"})
    assert calls[0]["redirect"] is False and calls[0]["retries"] is False


def test_archives_refuse_nonadditive_metrics_and_bind_scope():
    with pytest.raises(ValidationError, match="daily archives support"):
        QueryRequest(metric="visitors", resolution="daily", period=PERIOD)
    request = QueryRequest(
        metric="pageviews",
        resolution="daily",
        period={"start": "2022-01-01T00:00:00Z", "end": "2026-01-01T00:00:00Z"},
    )
    sql, params = build_query(request, org_id="tenant")
    assert "daily_rollups FINAL" in sql and params["org_id"] == "tenant"


def test_proxy_host_allowlist_uses_dns_and_keeps_other_peers_untrusted(monkeypatch):
    from types import SimpleNamespace

    from starlette.requests import Request

    from oriflux.security import network

    monkeypatch.setattr(
        network.socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("10.0.2.82", 0))]
    )
    network._proxy_addresses.cache_clear()
    app = SimpleNamespace(
        state=SimpleNamespace(
            settings=SimpleNamespace(
                trusted_proxy_hosts="tasks.proxy-ssl_app.webfacing", trusted_proxy_cidrs=""
            )
        )
    )

    def request(peer):
        return Request(
            {
                "type": "http",
                "app": app,
                "client": (peer, 1234),
                "headers": [(b"x-forwarded-for", b"198.51.100.23")],
            }
        )

    assert network.client_ip(request("10.0.2.82")) == "198.51.100.23"
    assert network.client_ip(request("10.0.2.83")) == "10.0.2.83"
    network._proxy_addresses.cache_clear()
