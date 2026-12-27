"""FastAPI dependencies: DB session, current user (JWT), read-key org, RBAC."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from oriflux.config import Settings
from oriflux.db.models import ApiKey, KeyScope, Membership, Role, User
from oriflux.security.access import project_scope
from oriflux.security.keys import hash_api_key, key_is_active
from oriflux.security.tokens import InvalidToken, decode_access_token

bearer = HTTPBearer(auto_error=False)

_ROLE_ORDER = {Role.viewer: 0, Role.admin: 1, Role.owner: 2}


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings_dep),
) -> User:
    token = credentials.credentials if credentials else request.cookies.get("oriflux_session")
    if not token:
        raise HTTPException(status_code=401, detail="missing bearer token")
    await check_session(request, token)
    try:
        user_id = decode_access_token(token, settings)
    except InvalidToken as exc:
        raise HTTPException(status_code=401, detail="invalid token") from exc
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="unknown user")
    return user


async def require_role(
    session: AsyncSession, user: User, org_id: uuid.UUID, minimum: Role
) -> Membership:
    """403 unless `user` holds at least `minimum` in the organization."""
    membership = await session.get(Membership, (user.id, org_id))
    if membership is None or _ROLE_ORDER[membership.role] < _ROLE_ORDER[minimum]:
        raise HTTPException(status_code=403, detail="insufficient role")
    return membership


async def require_read_key_org(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = Depends(get_session),
) -> str:
    """Authenticate a read-scoped API key; returns the org_id that scopes
    every registry query (row-level isolation, PRD §8.3)."""
    if credentials is None:
        raise HTTPException(status_code=401, detail="missing API key")
    result = await session.execute(
        select(ApiKey).where(ApiKey.key_hash == hash_api_key(credentials.credentials))
    )
    key = result.scalar_one_or_none()
    if key is None or not key_is_active(key):
        raise HTTPException(status_code=401, detail="invalid or revoked API key")
    if key.scope not in {KeyScope.read, KeyScope.admin}:
        raise HTTPException(status_code=403, detail="key lacks read scope")
    operation = getattr(request.scope.get("route"), "operation_id", None)
    if key.allowed_operations is not None and operation not in (
        "get_context",
        "list_projects",
        *key.allowed_operations,
    ):
        raise HTTPException(status_code=403, detail="operation not allowed by this key")
    project_scope.set(str(key.project_id) if key.project_id else None)
    request.state.api_key = key
    if key.project_id:
        target = request.path_params.get("project_id")
        if target and str(target) != str(key.project_id):
            raise HTTPException(status_code=403, detail="project not allowed by this key")
        # Fail closed for future endpoints until their metadata has a project boundary.
        if operation not in {
            "get_context",
            "list_projects",
            "query_metrics",
            "query_funnel",
            "query_retention",
            "get_overview",
            "get_geo_breakdown",
            "get_api_health",
            "get_insights",
            "get_alerts",
            "ask_oriflux",
            "export_csv",
        }:
            raise HTTPException(status_code=403, detail="project-scoped key unsupported here")
    now = datetime.now(tz=UTC)
    if (
        key.last_used_at is None
        or (now - key.last_used_at.replace(tzinfo=UTC)).total_seconds() > 60
    ):
        key.last_used_at = now
        await session.commit()
    return str(key.org_id)


async def require_admin_key(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = Depends(get_session),
) -> ApiKey:
    """Authenticate an administration key. Deliberately separate from
    `get_current_user`: the admin routes (members, billing, key issuance and
    revocation) stay session-only, and a route opts in to this key explicitly."""
    if credentials is None:
        raise HTTPException(status_code=401, detail="missing API key")
    key = await session.scalar(
        select(ApiKey).where(ApiKey.key_hash == hash_api_key(credentials.credentials))
    )
    if key is None or not key_is_active(key):
        raise HTTPException(status_code=401, detail="invalid or revoked API key")
    if key.scope != KeyScope.admin:
        raise HTTPException(status_code=403, detail="key lacks admin scope")
    return key


async def require_read_org(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings_dep),
) -> str:
    """Read access for the query surface, either caller (issue #7):

    - a read-scoped API key (org implied by the key), or
    - a dashboard JWT + `X-Oriflux-Org` header (membership checked,
      viewer is enough — reading is what viewers are for).
    """
    token = credentials.credentials if credentials else request.cookies.get("oriflux_session")
    if not token:
        raise HTTPException(status_code=401, detail="missing credentials")
    project_scope.set(None)
    if token.startswith("ofx_"):
        return await require_read_key_org(request, credentials, session)

    await check_session(request, token)
    try:
        user_id = decode_access_token(token, settings)
    except InvalidToken as exc:
        raise HTTPException(status_code=401, detail="invalid token") from exc
    org_header = request.headers.get("x-oriflux-org") or request.path_params.get("org_id")
    if not org_header:
        raise HTTPException(status_code=400, detail="X-Oriflux-Org header required with a JWT")
    try:
        org_id = uuid.UUID(str(org_header))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="X-Oriflux-Org must be an org id") from exc
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="unknown user")
    await require_role(session, user, org_id, Role.viewer)
    return str(org_id)


async def check_session(request: Request, token: str) -> None:
    redis = getattr(request.app.state, "redis", None)
    if redis is not None and await redis.get("oriflux:revoked:" + hash_api_key(token)):
        raise HTTPException(status_code=401, detail="session revoked")
    if request.cookies.get("oriflux_session") == token and request.method not in {"GET", "HEAD"}:
        origin = request.headers.get("origin")
        allowed = {
            request.app.state.settings.web_base_url.rstrip("/"),
            str(request.base_url).rstrip("/"),
        }
        if origin and origin not in allowed:
            raise HTTPException(status_code=403, detail="cross-origin session request refused")
