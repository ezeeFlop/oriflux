"""An agent onboards a product end to end, holding nothing but an
administration key: MCP tool, claim script, ingestion, then the first events
read back with the same key."""

import asyncio
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from tests.integration.conftest import API_URL, INGEST_URL, Tenant

pytestmark = pytest.mark.integration

SCRIPTS = Path(__file__).parents[3] / "mcp/claude_code_plugin/skills/onboard/scripts"


def _env(path: Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in path.read_text().splitlines())


async def test_a_product_is_onboarded_with_the_admin_key_alone(
    tenant: Tenant, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    headers = {"Authorization": f"Bearer {tenant.admin_key}"}
    async with (
        streamablehttp_client(f"{API_URL}/mcp", headers=headers) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        prepared = await session.call_tool(
            "prepare_product",
            {"slug": "papeterie", "name": "Papeterie", "surfaces": ["web", "api"]},
        )
        assert not prepared.isError, prepared.content
        text = prepared.content[0].text
        assert "ofx_ing_" not in text
        product = json.loads(text)

        redeemed = await asyncio.to_thread(
            subprocess.run,
            ["bash", SCRIPTS / "claim-keys.sh", "--api", API_URL, "--env-file", env_file],
            input=product["claim"],
            capture_output=True,
            text=True,
        )
        assert redeemed.returncode == 0, redeemed.stderr
        assert "ofx_ing_" not in redeemed.stdout + redeemed.stderr

        keys = _env(env_file)
        async with httpx.AsyncClient(base_url=INGEST_URL) as ingest:
            pageview = await ingest.post(
                "/api/v1/events",
                json={"type": "pageview", "url": "https://papeterie.example/"},
                headers={"Authorization": f"Bearer {keys['ORIFLUX_WEB_KEY']}"},
            )
            assert pageview.status_code == 202, pageview.text
            batch = await ingest.post(
                "/api/v1/api-metrics",
                json={"window_start": datetime.now(tz=UTC).isoformat(), "entries": []},
                headers={"Authorization": f"Bearer {keys['ORIFLUX_API_KEY']}"},
            )
            assert batch.status_code == 202, batch.text

        now = datetime.now(tz=UTC)
        query = {
            "metric": "pageviews",
            "filters": [{"dimension": "project_id", "op": "eq", "value": product["project"]["id"]}],
            "period": {
                "start": (now - timedelta(minutes=60)).isoformat(),
                "end": (now + timedelta(minutes=5)).isoformat(),
            },
        }
        for _attempt in range(30):
            result = await session.call_tool("query_metrics", query)
            assert not result.isError, result.content
            if json.loads(result.content[0].text)["results"][0]["value"] == 1:
                break
            await asyncio.sleep(0.5)
        else:
            pytest.fail("the first pageview never became readable")
