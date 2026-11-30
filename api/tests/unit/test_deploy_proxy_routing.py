"""Seam: how the proxies reach the services that read the client IP.

Through a Swarm VIP, IPVS rewrites the source address to the node's
load-balancer endpoint (lb-webfacing), so the peer never matches the trusted
proxy tasks (ORIFLUX_TRUSTED_PROXY_HOSTS) and every visitor got that internal
address: geo/ASN empty, one per-IP rate-limit bucket, visitor hash reduced to
the user agent (prod, 2026-10-15 → 2026-11-30). With DNS round robin the
proxies connect to the task IPs directly and the trusted peer is preserved.
Trusting the endpoint address instead would trust every container on the
shared network.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

STACK = Path(__file__).resolve().parents[3] / "deploy" / "docker-stack.yml"


@pytest.mark.parametrize("service", ["ingest", "api", "web"])
def test_ip_reading_hops_use_dns_round_robin(service: str) -> None:
    if not STACK.exists():
        pytest.skip("docker-stack.yml absent")
    stack: dict[str, Any] = yaml.safe_load(STACK.read_text())
    deploy = stack["services"][service].get("deploy", {})
    assert deploy.get("endpoint_mode") == "dnsrr", (
        f"{service} must use endpoint_mode: dnsrr so proxies reach task IPs, not a VIP"
    )
