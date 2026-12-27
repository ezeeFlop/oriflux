"""Product onboarding for agents, behind the administration key (ofx_adm_).

Two steps, so that an ingest key never appears in an agent's conversation:

1. `prepare_product` (REST and MCP) creates the project and its sources, and
   returns a claim: single-use, short-lived, stored hashed in Redis.
2. `claim` (REST only) mints the ingest keys. A local script redeems the claim
   and writes the keys straight into the product's env file.

An unredeemed claim leaves no key behind.
"""

import json
import secrets
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from urllib.parse import urljoin

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from oriflux.api.deps import bearer, get_session, get_settings_dep, require_admin_key
from oriflux.config import Settings
from oriflux.db.models import ApiKey, AuditEvent, KeyScope, SourceType
from oriflux.provisioning import ensure_project, ensure_source
from oriflux.security.keys import build_api_key, hash_api_key, key_is_active

router = APIRouter(prefix="/api/v1", tags=["products"])

CLAIM_TTL_S = 600
_CLAIM_PREFIX = "ofx_claim_"

Surface = Literal["web", "api"]


class ProductIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    name: str = Field(min_length=1, max_length=240)
    surfaces: Annotated[list[Surface], Field(min_length=1, max_length=2)]


class PreparedProject(BaseModel):
    id: str
    slug: str
    name: str
    created: bool


class PreparedSource(BaseModel):
    id: str
    type: Surface
    created: bool
    active_keys: int


class PreparedProduct(BaseModel):
    project: PreparedProject
    sources: list[PreparedSource]
    ingest_endpoint: str
    claim: str
    claim_expires_in_s: int


class ClaimedKeys(BaseModel):
    keys: dict[Surface, str]  # plaintext, shown exactly once
    endpoint: str


def _claim_store(request: Request) -> Redis:
    redis: Redis | None = getattr(request.app.state, "redis", None)
    if redis is None:
        raise HTTPException(status_code=503, detail="claims unavailable")
    return redis


def _claim_name(token: str) -> str:
    return "oriflux:claim:" + hash_api_key(token)


def _ingest_endpoint(settings: Settings) -> str:
    # self-hosted instances advertise a path relative to the dashboard
    return urljoin(settings.web_base_url.rstrip("/") + "/", settings.public_ingest_url).rstrip("/")


def _audit(key: ApiKey, action: str, target: uuid.UUID) -> AuditEvent:
    return AuditEvent(
        org_id=key.org_id, actor_id=f"key:{key.id}", action=action, target_id=str(target)
    )


async def _active_ingest_keys(session: AsyncSession, source_id: uuid.UUID) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(ApiKey)
        .where(
            ApiKey.source_id == source_id,
            ApiKey.scope == KeyScope.ingest,
            ApiKey.revoked_at.is_(None),
            or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > datetime.now(tz=UTC)),
        )
    )
    return count or 0


@router.post(
    "/products",
    operation_id="prepare_product",
    summary="Create a product's project and sources if missing, and return a single-use claim",
)
async def prepare_product(
    payload: ProductIn,
    request: Request,
    key: ApiKey = Depends(require_admin_key),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings_dep),
) -> PreparedProduct:
    """Idempotent: existing projects and sources are reused as they are.

    The claim is not a key. Redeem it with the plugin's claim-keys script, which
    writes the ingest keys into the product's env file. `active_keys` above zero
    means the source already has a key in use: redeeming adds another one."""
    redis = _claim_store(request)
    try:
        project, created = await ensure_project(session, key.org_id, payload.slug, payload.name)
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="project just created, retry") from exc
    if created:
        session.add(_audit(key, "project.create", project.id))
    sources = []
    for surface in dict.fromkeys(payload.surfaces):
        source, new = await ensure_source(
            session, project, SourceType(surface), f"{project.name} ({surface})"
        )
        if new:
            session.add(_audit(key, "source.create", source.id))
        sources.append(
            PreparedSource(
                id=str(source.id),
                type=surface,
                created=new,
                active_keys=await _active_ingest_keys(session, source.id),
            )
        )
    result = PreparedProduct(
        project=PreparedProject(
            id=str(project.id), slug=project.slug, name=project.name, created=created
        ),
        sources=sources,
        ingest_endpoint=_ingest_endpoint(settings),
        claim=_CLAIM_PREFIX + secrets.token_urlsafe(32),
        claim_expires_in_s=CLAIM_TTL_S,
    )
    await session.commit()
    grant = {"key_id": str(key.id), "sources": {s.type: s.id for s in sources}}
    await redis.set(_claim_name(result.claim), json.dumps(grant), ex=CLAIM_TTL_S)
    return result


@router.post("/products/claim", summary="Redeem a claim for ingest keys, once")
async def claim_ingest_keys(
    request: Request,
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings_dep),
) -> ClaimedKeys:
    refused = HTTPException(status_code=401, detail="claim unknown, expired or already used")
    if credentials is None or not credentials.credentials.startswith(_CLAIM_PREFIX):
        raise refused
    # GETDEL is atomic: of two concurrent redemptions, one gets nothing
    raw = await _claim_store(request).getdel(_claim_name(credentials.credentials))
    if raw is None:
        raise refused
    grant: dict[str, Any] = json.loads(raw)
    admin_key = await session.get(ApiKey, uuid.UUID(grant["key_id"]))
    if admin_key is None or not key_is_active(admin_key):
        raise refused
    keys: dict[Surface, str] = {}
    for surface, source_id in grant["sources"].items():
        row, plaintext = build_api_key(
            org_id=admin_key.org_id,
            scope=KeyScope.ingest,
            source_id=uuid.UUID(source_id),
            name="onboard",
        )
        session.add(row)
        await session.flush()
        session.add(_audit(admin_key, "key.issue.ingest", row.id))
        keys[surface] = plaintext
    await session.commit()
    response.headers["Cache-Control"] = "no-store"
    return ClaimedKeys(keys=keys, endpoint=_ingest_endpoint(settings))
