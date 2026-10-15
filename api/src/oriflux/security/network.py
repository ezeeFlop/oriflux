"""Forwarded addresses are accepted only from explicitly trusted proxy networks."""

import ipaddress
import socket
import time
from functools import lru_cache

from starlette.requests import Request


@lru_cache(maxsize=32)
def _proxy_addresses(hosts: str, epoch: int) -> frozenset[str]:
    """Refresh operator-selected Swarm task addresses every five seconds.

    DNS failures fail closed; request headers can never select a hostname.
    """
    addresses: set[str] = set()
    for host in hosts.split(","):
        if host.strip():
            try:
                addresses.update(
                    str(row[4][0])
                    for row in socket.getaddrinfo(host.strip(), None, type=socket.SOCK_STREAM)
                )
            except OSError:
                continue
    return frozenset(addresses)


def client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    settings = getattr(request.app.state, "settings", None)
    networks = [
        ipaddress.ip_network(cidr.strip())
        for cidr in (getattr(settings, "trusted_proxy_cidrs", "") or "").split(",")
        if cidr.strip()
    ]

    proxy_addresses = _proxy_addresses(
        getattr(settings, "trusted_proxy_hosts", "") or "", int(time.monotonic() // 5)
    )

    def trusted(value: str) -> bool:
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            return False
        return value in proxy_addresses or any(address in network for network in networks)

    if not trusted(peer):
        return peer
    for hop in reversed(request.headers.get("x-forwarded-for", "").split(",")):
        hop = hop.strip()
        if not hop:
            continue
        try:
            ipaddress.ip_address(hop)
        except ValueError:
            return peer
        peer = hop
        if not trusted(hop):
            break
    return peer
