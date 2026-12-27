"""Seam: the organization administration key (ofx_adm_).

One credential for an agent that onboards products: it reads like a read key
and provisions a project, its sources and their ingest keys. It must open
nothing else, and ingest keys must never transit through an MCP result: the
tool returns a single-use claim that a local script redeems.
"""

import json
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fakeredis import FakeAsyncRedis
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from oriflux.api.main import create_app
from oriflux.config import Settings
from oriflux.db.models import ApiKey, AuditEvent, KeyScope, Project, Source
from oriflux.ingest.auth import IngestKeyResolver, WrongScope
from tests.unit.conftest import FakeExecutor, FakeGoogle, login

SETTINGS = Settings(
    jwt_secret="unit-test-secret",
    web_base_url="https://app.example.test",
    public_ingest_url="https://in.example.test",
)
PRODUCT = {"slug": "papeterie", "name": "Papeterie", "surfaces": ["web", "api"]}


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def redis() -> FakeAsyncRedis:
    return FakeAsyncRedis()


@pytest.fixture
def app(db_sessionmaker: async_sessionmaker[AsyncSession], redis: FakeAsyncRedis) -> FastAPI:
    return create_app(
        executor=FakeExecutor(),
        settings=SETTINGS,
        session_factory=db_sessionmaker,
        google_verifier=FakeGoogle(),
        redis=redis,
    )


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
        yield c


@pytest.fixture
async def owner(client: httpx.AsyncClient) -> dict[str, str]:
    headers = await login(client, "alice")
    client.cookies.clear()  # the session must never stand in for the key
    return headers


@pytest.fixture
async def org_id(client: httpx.AsyncClient, owner: dict[str, str]) -> str:
    response = await client.post("/api/v1/orgs", json={"slug": "spt", "name": "SPT"}, headers=owner)
    return str(response.json()["id"])


async def issue(client: httpx.AsyncClient, org_id: str, headers: dict[str, str]) -> str:
    response = await client.post(
        f"/api/v1/orgs/{org_id}/admin-keys", json={"name": "claude-code"}, headers=headers
    )
    assert response.status_code == 201, response.text
    return str(response.json()["key"])


@pytest.fixture
async def admin_key(client: httpx.AsyncClient, org_id: str, owner: dict[str, str]) -> str:
    return await issue(client, org_id, owner)


async def prepare(client: httpx.AsyncClient, key: str, **changes: object) -> httpx.Response:
    return await client.post("/api/v1/products", json={**PRODUCT, **changes}, headers=bearer(key))


async def claim(client: httpx.AsyncClient, token: str) -> httpx.Response:
    return await client.post("/api/v1/products/claim", headers=bearer(token))


class TestIssuance:
    async def test_an_admin_session_issues_an_expiring_audited_key(
        self,
        client: httpx.AsyncClient,
        org_id: str,
        owner: dict[str, str],
        db_sessionmaker: async_sessionmaker[AsyncSession],
    ) -> None:
        response = await client.post(
            f"/api/v1/orgs/{org_id}/admin-keys", json={"name": "claude-code"}, headers=owner
        )
        assert response.status_code == 201
        assert response.json()["key"].startswith("ofx_adm_")
        assert response.json()["scope"] == "admin"
        async with db_sessionmaker() as session:
            key = (
                await session.execute(select(ApiKey).where(ApiKey.scope == KeyScope.admin))
            ).scalar_one()
            assert key.expires_at is not None
            lifetime = key.expires_at.replace(tzinfo=UTC) - datetime.now(tz=UTC)
            assert timedelta(days=89) < lifetime <= timedelta(days=90)
            actions = (await session.scalars(select(AuditEvent.action))).all()
            assert "key.issue.admin" in actions

    @pytest.mark.parametrize("days", [0, 366, None])
    async def test_it_cannot_outlive_a_year(
        self, client: httpx.AsyncClient, org_id: str, owner: dict[str, str], days: int | None
    ) -> None:
        response = await client.post(
            f"/api/v1/orgs/{org_id}/admin-keys",
            json={"name": "x", "expires_in_days": days},
            headers=owner,
        )
        assert response.status_code == 422

    async def test_a_viewer_cannot_issue_one(
        self, client: httpx.AsyncClient, org_id: str, owner: dict[str, str]
    ) -> None:
        await client.post(
            f"/api/v1/orgs/{org_id}/members",
            json={"email": "bob@sponge-theory.io", "role": "viewer"},
            headers=owner,
        )
        viewer = await login(client, "bob")
        client.cookies.clear()
        response = await client.post(
            f"/api/v1/orgs/{org_id}/admin-keys", json={"name": "x"}, headers=viewer
        )
        assert response.status_code == 403


class TestReading:
    async def test_it_reads_like_a_read_key(
        self, client: httpx.AsyncClient, admin_key: str
    ) -> None:
        context = await client.get("/api/v1/context", headers=bearer(admin_key))
        assert context.status_code == 200
        assert context.json()["scope"] == "admin"
        projects = await client.get("/api/v1/projects", headers=bearer(admin_key))
        assert projects.status_code == 200


class TestPrepareProduct:
    async def test_it_creates_the_project_and_one_source_per_surface(
        self, client: httpx.AsyncClient, admin_key: str
    ) -> None:
        response = await prepare(client, admin_key)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["project"]["slug"] == "papeterie"
        assert body["project"]["created"] is True
        assert [(s["type"], s["created"], s["active_keys"]) for s in body["sources"]] == [
            ("web", True, 0),
            ("api", True, 0),
        ]
        assert body["ingest_endpoint"] == "https://in.example.test"

    async def test_the_result_holds_no_ingest_key(
        self, client: httpx.AsyncClient, admin_key: str
    ) -> None:
        response = await prepare(client, admin_key)
        assert "ofx_ing_" not in response.text
        assert response.json()["claim"].startswith("ofx_claim_")

    async def test_running_it_again_reuses_what_exists(
        self,
        client: httpx.AsyncClient,
        admin_key: str,
        db_sessionmaker: async_sessionmaker[AsyncSession],
    ) -> None:
        first = (await prepare(client, admin_key, surfaces=["web"])).json()
        await claim(client, first["claim"])
        second = (await prepare(client, admin_key, name="Renamed")).json()
        assert second["project"] == {**first["project"], "created": False}
        assert [(s["type"], s["created"], s["active_keys"]) for s in second["sources"]] == [
            ("web", False, 1),
            ("api", True, 0),
        ]
        async with db_sessionmaker() as session:
            assert await session.scalar(select(func.count()).select_from(Project)) == 1
            assert await session.scalar(select(func.count()).select_from(Source)) == 2

    async def test_the_same_slug_in_another_organization_is_untouched(
        self, client: httpx.AsyncClient, admin_key: str
    ) -> None:
        mine = (await prepare(client, admin_key)).json()
        other = await login(client, "bob")
        client.cookies.clear()
        org = await client.post("/api/v1/orgs", json={"slug": "bob", "name": "Bob"}, headers=other)
        theirs = (await prepare(client, await issue(client, org.json()["id"], other))).json()
        assert theirs["project"]["created"] is True
        assert theirs["project"]["id"] != mine["project"]["id"]

    async def test_creations_are_audited_under_the_key(
        self,
        client: httpx.AsyncClient,
        admin_key: str,
        db_sessionmaker: async_sessionmaker[AsyncSession],
    ) -> None:
        body = (await prepare(client, admin_key)).json()
        await claim(client, body["claim"])
        async with db_sessionmaker() as session:
            key_id = await session.scalar(select(ApiKey.id).where(ApiKey.scope == KeyScope.admin))
            actions = (
                await session.scalars(
                    select(AuditEvent.action).where(AuditEvent.actor_id == f"key:{key_id}")
                )
            ).all()
        assert sorted(actions) == [
            "key.issue.ingest",
            "key.issue.ingest",
            "project.create",
            "source.create",
            "source.create",
        ]

    @pytest.mark.parametrize(
        "changes", [{"slug": "Not A Slug"}, {"surfaces": []}, {"surfaces": ["app"]}, {"name": ""}]
    )
    async def test_invalid_input_is_rejected(
        self, client: httpx.AsyncClient, admin_key: str, changes: dict[str, object]
    ) -> None:
        assert (await prepare(client, admin_key, **changes)).status_code == 422

    async def test_other_credentials_are_refused(
        self, client: httpx.AsyncClient, org_id: str, owner: dict[str, str]
    ) -> None:
        read = await client.post(f"/api/v1/orgs/{org_id}/keys", json={"name": "r"}, headers=owner)
        assert (await prepare(client, read.json()["key"])).status_code == 403
        assert (await prepare(client, "ofx_adm_unknown")).status_code == 401
        assert (await client.post("/api/v1/products", json=PRODUCT)).status_code == 401


class TestClaim:
    async def test_it_yields_one_working_ingest_key_per_surface(
        self,
        client: httpx.AsyncClient,
        admin_key: str,
        db_sessionmaker: async_sessionmaker[AsyncSession],
    ) -> None:
        prepared = (await prepare(client, admin_key)).json()
        response = await claim(client, prepared["claim"])
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        body = response.json()
        assert body["endpoint"] == "https://in.example.test"
        resolver = IngestKeyResolver(db_sessionmaker, cache_ttl_s=0)
        for source in prepared["sources"]:
            resolved = await resolver.resolve(body["keys"][source["type"]])
            assert resolved.source_id == source["id"]

    async def test_it_works_once(self, client: httpx.AsyncClient, admin_key: str) -> None:
        token = (await prepare(client, admin_key)).json()["claim"]
        assert (await claim(client, token)).status_code == 200
        assert (await claim(client, token)).status_code == 401

    async def test_it_expires(
        self, client: httpx.AsyncClient, admin_key: str, redis: FakeAsyncRedis
    ) -> None:
        body = (await prepare(client, admin_key)).json()
        assert body["claim_expires_in_s"] == 600
        stored = await redis.keys("oriflux:claim:*")
        assert len(stored) == 1
        assert 0 < await redis.ttl(stored[0]) <= 600
        assert body["claim"].encode() not in stored[0]

    async def test_it_dies_with_the_admin_key(
        self, client: httpx.AsyncClient, admin_key: str, org_id: str, owner: dict[str, str]
    ) -> None:
        token = (await prepare(client, admin_key)).json()["claim"]
        keys = (await client.get(f"/api/v1/orgs/{org_id}/keys", headers=owner)).json()
        await client.delete(f"/api/v1/keys/{keys[0]['id']}", headers=owner)
        assert (await claim(client, token)).status_code == 401

    async def test_an_admin_key_is_not_a_claim(
        self, client: httpx.AsyncClient, admin_key: str
    ) -> None:
        assert (await claim(client, admin_key)).status_code == 401


# Every state-changing or body-carrying route an admin key may call.
ALLOWED = {
    "prepare_product",
    # the read surface, same as a read key
    "query_metrics",
    "query_funnel",
    "query_retention",
    "get_overview",
    "get_geo_breakdown",
    "get_api_health",
    "export_csv",
    "ask_oriflux",
}
# No credential is involved, or the route checks its own token or signature.
PUBLIC = {
    "/api/v1/auth/google",
    "/api/v1/auth/logout",
    "/api/v1/billing/webhook",
    "/api/v1/classification/classify",
    "/api/v1/products/claim",
    "/public/{token}/query",
}


class TestBoundary:
    async def test_it_opens_no_other_mutating_route(
        self, app: FastAPI, client: httpx.AsyncClient, admin_key: str, org_id: str
    ) -> None:
        project_id = (await prepare(client, admin_key)).json()["project"]["id"]
        payload = {"kind": "release", "text": "v1", "happened_at": "2026-12-27T00:00:00Z"}
        checked = []
        for path, methods in app.openapi()["paths"].items():
            if path in PUBLIC:
                continue
            for method, operation in methods.items():
                if method == "get" or operation["operationId"] in ALLOWED:
                    continue
                url = path.replace("{org_id}", org_id)
                url = re.sub(r"\{\w+\}", project_id, url)
                response = await client.request(
                    method, url, json=payload, headers=bearer(admin_key)
                )
                assert response.status_code in {401, 403}, f"{method} {path}"
                checked.append(path)
        assert "/api/v1/orgs/{org_id}/admin-keys" in checked
        assert "/api/v1/orgs/{org_id}/members" in checked
        assert "/api/v1/projects/{project_id}/annotations" in checked
        assert "/api/v1/projects/{project_id}/connectors" in checked
        assert len(checked) > 20

    @pytest.mark.parametrize("path", ["keys", "members", "audit-events", "billing"])
    async def test_it_does_not_read_the_administration_either(
        self, client: httpx.AsyncClient, admin_key: str, org_id: str, path: str
    ) -> None:
        response = await client.get(f"/api/v1/orgs/{org_id}/{path}", headers=bearer(admin_key))
        assert response.status_code == 401

    async def test_it_cannot_ingest(
        self, admin_key: str, db_sessionmaker: async_sessionmaker[AsyncSession]
    ) -> None:
        with pytest.raises(WrongScope):
            await IngestKeyResolver(db_sessionmaker, cache_ttl_s=0).resolve(admin_key)


async def tool_names(client: httpx.AsyncClient, key: str) -> set[str]:
    response = await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Accept": "application/json, text/event-stream", **bearer(key)},
    )
    assert response.status_code == 200, response.text
    return {tool["name"] for tool in response.json()["result"]["tools"]}


class TestMcp:
    async def test_only_an_admin_key_sees_the_provisioning_tool(
        self, client: httpx.AsyncClient, admin_key: str, org_id: str, owner: dict[str, str]
    ) -> None:
        read = await client.post(f"/api/v1/orgs/{org_id}/keys", json={"name": "r"}, headers=owner)
        for_reader = await tool_names(client, read.json()["key"])
        assert "prepare_product" not in for_reader
        assert await tool_names(client, admin_key) == for_reader | {"prepare_product"}

    async def test_the_tool_call_returns_a_claim_and_no_key(
        self, client: httpx.AsyncClient, admin_key: str
    ) -> None:
        response = await client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "prepare_product", "arguments": PRODUCT},
            },
            headers={"Accept": "application/json, text/event-stream", **bearer(admin_key)},
        )
        text = response.json()["result"]["content"][0]["text"]
        assert "ofx_ing_" not in text
        assert (await claim(client, json.loads(text)["claim"])).status_code == 200
