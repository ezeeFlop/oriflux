"""Bound request bodies and analytical concurrency before application work."""

import asyncio
import hashlib
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from oriflux.config import Settings
from oriflux.ratelimit import RateLimited, RateLimiter
from oriflux.security.access import project_scope
from oriflux.security.network import client_ip


class RequestGuards:
    def __init__(self, app: ASGIApp, settings: Settings, analytics: bool = False) -> None:
        self.app = app
        self.settings = settings
        self.analytics = analytics
        self.slots = asyncio.Semaphore(settings.query_max_concurrent)
        self.queued = 0

    async def _acquire_slot(self) -> bool:
        """Wait for an analytical slot; False when the queue is full or slow."""
        if self.slots.locked() and self.queued >= self.settings.query_max_queued:
            return False
        self.queued += 1
        try:
            async with asyncio.timeout(self.settings.query_queue_timeout_s):
                await self.slots.acquire()
        except TimeoutError:
            return False
        finally:
            self.queued -= 1
        return True

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        context = project_scope.set(None)
        acquired = False
        try:
            request = Request(scope)
            if self.analytics and request.url.path != "/healthz":
                redis = getattr(request.app.state, "redis", None)
                if redis is not None:
                    bearer = request.headers.get("authorization", "")
                    session_token = request.cookies.get("oriflux_session", "")
                    limiter = RateLimiter(
                        redis,
                        namespace="query",
                        per_key=(
                            self.settings.dashboard_rate_limit_per_session
                            if session_token and not bearer
                            else self.settings.query_rate_limit_per_key
                        ),
                        per_ip=self.settings.query_rate_limit_per_ip,
                    )
                    try:
                        if not scope.get("oriflux_internal"):
                            await limiter.check_ip(client_ip(request))
                        token = bearer or session_token
                        # Public bootstrap and logout must remain reachable after
                        # exhausting the session's analytical budget. IP limits stay.
                        key_exempt = {"/mcp", "/api/v1/config", "/api/v1/auth/logout", "/version"}
                        if token and request.url.path.rstrip("/") not in key_exempt:
                            digest = hashlib.sha256(token.encode()).hexdigest()
                            await limiter.check_key("read:" + digest)
                    except RateLimited:
                        await JSONResponse(
                            {"detail": "request rate limit exceeded"},
                            429,
                            headers={"Retry-After": "60"},
                        )(scope, receive, send)
                        return
            messages: list[Any] = []
            size = 0
            while True:
                message = await receive()
                messages.append(message)
                size += len(message.get("body", b""))
                if size > self.settings.request_max_bytes:
                    await JSONResponse({"detail": "request body too large"}, 413)(
                        scope, receive, send
                    )
                    return
                if not message.get("more_body", False):
                    break

            async def replay() -> Any:
                return messages.pop(0) if messages else await receive()

            if self.analytics and request.method == "POST" and request.url.path != "/mcp":
                acquired = await self._acquire_slot()
                if not acquired:
                    await JSONResponse(
                        {"detail": "too many concurrent requests"},
                        429,
                        headers={"Retry-After": "1"},
                    )(scope, replay, send)
                    return
            await self.app(scope, replay, send)
        finally:
            if acquired:
                self.slots.release()
            project_scope.reset(context)
