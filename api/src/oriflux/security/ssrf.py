"""SSRF protection for user-supplied webhook URLs (PRD §9, Rayonne pattern).

Outbound notification targets must be public https endpoints: every address
the hostname resolves to has to be globally routable — no loopback, RFC1918,
link-local (cloud metadata!), or otherwise reserved space.
"""

import ipaddress
import socket
from urllib.parse import urlsplit


def validate_public_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.username or parts.password or parts.fragment:
        raise ValueError("webhook URLs must use https")
    host = parts.hostname
    if not host:
        raise ValueError("webhook URL has no host")
    try:
        infos = socket.getaddrinfo(host, parts.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError(f"webhook host does not resolve: {host!r}") from exc
    if not infos:
        raise ValueError("webhook host has no address")
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise ValueError("webhook host resolves to a non-public address")


def post_public_json(url: str, payload: dict[str, str]) -> None:
    """Connect to a validated IP while verifying the original TLS hostname.

    No proxies, redirects or second DNS lookup may change the destination.
    """
    import json

    import urllib3

    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("webhooks require an https URL without credentials")
    port = parts.port or 443
    infos = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    addresses = [str(info[4][0]) for info in infos]
    if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses):
        raise ValueError("webhook destination is not public")
    target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    with urllib3.HTTPSConnectionPool(
        addresses[0],
        port=port,
        assert_hostname=parts.hostname,
        server_hostname=parts.hostname,
        cert_reqs="CERT_REQUIRED",
        timeout=urllib3.Timeout(connect=3, read=5),
    ) as pool:
        response = pool.request(
            "POST",
            target,
            body=json.dumps(payload).encode(),
            headers={"Host": parts.netloc, "Content-Type": "application/json"},
            redirect=False,
            retries=False,
            preload_content=False,
        )
        try:
            if not 200 <= response.status < 300:
                raise ValueError(f"webhook returned HTTP {response.status}")
        finally:
            response.close()
