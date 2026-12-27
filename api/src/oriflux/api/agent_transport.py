"""Authenticated, stateless MCP transport over the existing REST tool registry."""

from typing import Any

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from oriflux.api.deps import bearer, get_session
from oriflux.db.models import ApiKey, KeyScope
from oriflux.security.keys import hash_api_key, key_is_active


async def require_agent_key(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = Depends(get_session),
) -> ApiKey:
    if credentials is None:
        raise HTTPException(status_code=401, detail="missing agent key")
    key = await session.scalar(
        select(ApiKey).where(ApiKey.key_hash == hash_api_key(credentials.credentials))
    )
    if key is None or not key_is_active(key):
        raise HTTPException(status_code=401, detail="invalid agent key")
    if key.scope not in {KeyScope.read, KeyScope.annotate, KeyScope.admin}:
        raise HTTPException(status_code=403, detail="agent key scope required")
    return key


class AgentResponse(Response):
    def __init__(self, server: Any) -> None:
        super().__init__()
        self.server = server

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # No sessions are retained between HTTP requests, including initialize.
        # Per-request task groups terminate transports even on disconnect/error.
        manager = StreamableHTTPSessionManager(
            app=self.server,
            stateless=True,
            json_response=True,
        )
        async with manager.run():
            await manager.handle_request(scope, receive, send)
