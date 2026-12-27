"""Admin REST: organizations → projects → sources → API keys, RBAC-guarded.

Ingest keys are issued per source (PRD §5.1); read keys are org-wide (used
by the dashboard, MCP and external consumers). Plaintext keys appear once
in the issuance response and are never retrievable again.

Deferred from PRD §9 to later issues: admin-access audit log and strict
CORS (wired when the web dashboard exists and origins are known).
"""

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from oriflux.api.deps import get_current_user, get_session, require_role
from oriflux.db.models import (
    ApiKey,
    AuditEvent,
    KeyScope,
    Membership,
    Organization,
    Plan,
    Project,
    Role,
    Source,
    SourceType,
    User,
)
from oriflux.security.keys import build_api_key

router = APIRouter(prefix="/api/v1", tags=["admin"])


class OrgIn(BaseModel):
    slug: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    name: str = Field(min_length=1, max_length=255)


class OrgOut(BaseModel):
    id: str
    slug: str
    name: str


class ProjectIn(OrgIn):
    pass


class ProjectOut(BaseModel):
    id: str
    org_id: str
    slug: str
    name: str


class SourceIn(BaseModel):
    type: SourceType
    name: str


class SourceOut(BaseModel):
    id: str
    project_id: str
    type: SourceType
    name: str


class KeyIn(BaseModel):
    name: str = Field(default="", max_length=255)
    project_id: uuid.UUID | None = None
    expires_in_days: int | None = Field(default=None, ge=1, le=365)
    allowed_operations: list[str] | None = Field(default=None, max_length=32)


class IngestKeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=255)


class AdminKeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=255)
    expires_in_days: int = Field(default=90, ge=1, le=365)  # never permanent


class KeyOut(BaseModel):
    """Listing shape: the prefix identifies a key, the secret never reappears."""

    id: str
    scope: KeyScope
    name: str
    key_prefix: str
    source_id: str | None
    revoked: bool
    created_at: datetime
    project_id: str | None
    expires_at: datetime | None
    last_used_at: datetime | None
    allowed_operations: list[str] | None


class IssuedKeyOut(BaseModel):
    id: str
    key: str  # plaintext — shown exactly once
    key_prefix: str
    scope: KeyScope
    name: str


class MemberIn(BaseModel):
    email: str = Field(max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    role: Role


class MemberOut(BaseModel):
    user_id: str
    org_id: str
    role: Role


class MemberRow(BaseModel):
    user_id: str
    email: str
    name: str
    role: Role


@router.post("/orgs", status_code=201)
async def create_org(
    payload: OrgIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> OrgOut:
    exists = (
        await session.execute(select(Organization).where(Organization.slug == payload.slug))
    ).scalar_one_or_none()
    if exists is not None:
        raise HTTPException(status_code=409, detail="slug already taken")
    org = Organization(slug=payload.slug, name=payload.name)
    session.add(org)
    try:
        await session.flush()
        session.add(Membership(user_id=user.id, org_id=org.id, role=Role.owner))
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="slug already taken") from exc
    return OrgOut(id=str(org.id), slug=org.slug, name=org.name)


@router.post("/orgs/{org_id}/projects", status_code=201)
async def create_project(
    org_id: uuid.UUID,
    payload: ProjectIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> ProjectOut:
    await require_role(session, user, org_id, Role.admin)
    project = Project(org_id=org_id, slug=payload.slug, name=payload.name)
    session.add(project)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="project slug already taken") from exc
    return ProjectOut(id=str(project.id), org_id=str(org_id), slug=project.slug, name=project.name)


@router.get("/orgs/{org_id}/projects")
async def list_org_projects(
    org_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[ProjectOut]:
    await require_role(session, user, org_id, Role.viewer)
    projects = (
        (
            await session.execute(
                select(Project).where(Project.org_id == org_id).order_by(Project.slug)
            )
        )
        .scalars()
        .all()
    )
    return [
        ProjectOut(id=str(p.id), org_id=str(org_id), slug=p.slug, name=p.name) for p in projects
    ]


@router.post("/projects/{project_id}/sources", status_code=201)
async def create_source(
    project_id: uuid.UUID,
    payload: SourceIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> SourceOut:
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    await require_role(session, user, project.org_id, Role.admin)
    source = Source(project_id=project_id, type=payload.type, name=payload.name)
    session.add(source)
    await session.commit()
    return SourceOut(
        id=str(source.id), project_id=str(project_id), type=source.type, name=source.name
    )


@router.get("/projects/{project_id}/sources")
async def list_project_sources(
    project_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[SourceOut]:
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    await require_role(session, user, project.org_id, Role.viewer)
    sources = (
        (
            await session.execute(
                select(Source).where(Source.project_id == project_id).order_by(Source.created_at)
            )
        )
        .scalars()
        .all()
    )
    return [
        SourceOut(id=str(s.id), project_id=str(project_id), type=s.type, name=s.name)
        for s in sources
    ]


@router.get("/orgs/{org_id}/keys")
async def list_org_keys(
    org_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[KeyOut]:
    await require_role(session, user, org_id, Role.admin)
    # ingest keys carry no project_id of their own: their boundary is the
    # source's project, so report that one (not "all projects")
    keys = (
        await session.execute(
            select(ApiKey, Source.project_id)
            .outerjoin(Source, Source.id == ApiKey.source_id)
            .where(ApiKey.org_id == org_id)
            .order_by(ApiKey.created_at)
        )
    ).all()
    return [
        KeyOut(
            id=str(k.id),
            scope=k.scope,
            name=k.name,
            key_prefix=k.key_prefix,
            source_id=str(k.source_id) if k.source_id is not None else None,
            revoked=k.revoked_at is not None,
            created_at=k.created_at,
            project_id=str(project_id) if (project_id := source_project or k.project_id) else None,
            expires_at=k.expires_at,
            last_used_at=k.last_used_at,
            allowed_operations=k.allowed_operations,
        )
        for k, source_project in keys
    ]


@router.post("/sources/{source_id}/keys", status_code=201)
async def issue_ingest_key(
    source_id: uuid.UUID,
    payload: IngestKeyIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> IssuedKeyOut:
    source = await session.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="source not found")
    project = await session.get(Project, source.project_id)
    assert project is not None  # FK guarantees it
    await require_role(session, user, project.org_id, Role.admin)

    key, plaintext = build_api_key(
        org_id=project.org_id, scope=KeyScope.ingest, source_id=source_id, name=payload.name
    )
    session.add(key)
    await session.flush()
    session.add(
        AuditEvent(
            org_id=key.org_id,
            actor_id=str(user.id),
            action=f"key.issue.{key.scope.value}",
            target_id=str(key.id),
        )
    )
    await session.commit()
    return IssuedKeyOut(
        id=str(key.id),
        key=plaintext,
        key_prefix=key.key_prefix,
        scope=KeyScope.ingest,
        name=key.name,
    )


@router.post("/orgs/{org_id}/keys", status_code=201)
async def issue_read_key(
    org_id: uuid.UUID,
    payload: KeyIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> IssuedKeyOut:
    await require_role(session, user, org_id, Role.admin)
    if payload.project_id:
        project = await session.get(Project, payload.project_id)
        if project is None or project.org_id != org_id:
            raise HTTPException(status_code=404, detail="project not found")
    key, plaintext = build_api_key(
        org_id=org_id,
        scope=KeyScope.read,
        name=payload.name,
        project_id=payload.project_id,
        expires_at=datetime.now(tz=UTC) + timedelta(days=payload.expires_in_days)
        if payload.expires_in_days
        else None,
        allowed_operations=payload.allowed_operations,
    )
    session.add(key)
    await session.flush()
    session.add(
        AuditEvent(
            org_id=key.org_id,
            actor_id=str(user.id),
            action=f"key.issue.{key.scope.value}",
            target_id=str(key.id),
        )
    )
    await session.commit()
    return IssuedKeyOut(
        id=str(key.id),
        key=plaintext,
        key_prefix=key.key_prefix,
        scope=KeyScope.read,
        name=key.name,
    )


@router.delete("/keys/{key_id}", status_code=204)
async def revoke_key(
    key_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> None:
    key = await session.get(ApiKey, key_id)
    if key is None:
        raise HTTPException(status_code=404, detail="key not found")
    await require_role(session, user, key.org_id, Role.admin)
    if key.revoked_at is None:
        key.revoked_at = datetime.now(tz=UTC)
        session.add(
            AuditEvent(
                org_id=key.org_id, actor_id=str(user.id), action="key.revoke", target_id=str(key.id)
            )
        )
        await session.commit()


class UsageOut(BaseModel):
    """Plan + this month's consumption (issue #61). pct is None on
    unlimited plans (or when no plan row matches — the gate fails open)."""

    plan_slug: str
    plan_name: str | None
    monthly_events: int | None
    used: int
    pct: float | None


@router.get("/orgs/{org_id}/usage")
async def org_usage(
    org_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> UsageOut:
    await require_role(session, user, org_id, Role.viewer)
    org = await session.get(Organization, org_id)
    if org is None:
        raise HTTPException(status_code=404, detail="org not found")
    plan = await session.get(Plan, org.plan_slug)
    month_key = f"oriflux:quota:{org_id}:{datetime.now(tz=UTC):%Y%m}"
    raw = await request.app.state.redis.get(month_key)
    used = int(raw) if raw is not None else 0
    limit = plan.monthly_events if plan is not None else None
    pct = round(used / limit * 100, 1) if limit else None
    return UsageOut(
        plan_slug=org.plan_slug,
        plan_name=plan.name if plan is not None else None,
        monthly_events=limit,
        used=used,
        pct=pct,
    )


@router.get("/orgs/{org_id}/members")
async def list_members(
    org_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[MemberRow]:
    await require_role(session, user, org_id, Role.viewer)
    rows = (
        await session.execute(
            select(Membership, User)
            .join(User, User.id == Membership.user_id)
            .where(Membership.org_id == org_id)
            .order_by(User.email)
        )
    ).all()
    return [MemberRow(user_id=str(u.id), email=u.email, name=u.name, role=m.role) for m, u in rows]


@router.post("/orgs/{org_id}/members", status_code=201)
async def add_member(
    org_id: uuid.UUID,
    payload: MemberIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> MemberOut:
    # Serialize membership mutations on the organization, including two owners
    # demoting one another concurrently.
    await session.execute(select(Organization).where(Organization.id == org_id).with_for_update())
    actor = await require_role(session, user, org_id, Role.admin)
    member = (
        await session.execute(select(User).where(User.email == payload.email))
    ).scalar_one_or_none()
    if member is None:
        # pre-provisioned account: linked to Google on the member's first login
        member = User(email=payload.email)
        session.add(member)
        await session.flush()
    membership = await session.get(Membership, (member.id, org_id))
    # Owner is not grantable/revocable by admins: an admin could otherwise
    # mint themselves owner or demote the actual owner.
    touches_owner = payload.role == Role.owner or (
        membership is not None and membership.role == Role.owner
    )
    if touches_owner and actor.role != Role.owner:
        raise HTTPException(status_code=403, detail="only an owner can manage the owner role")
    if membership is None:
        membership = Membership(user_id=member.id, org_id=org_id, role=payload.role)
        session.add(membership)
    else:
        if membership.role == Role.owner and payload.role != Role.owner:
            await _keep_owner(session, org_id)
        membership.role = payload.role
    session.add(
        AuditEvent(
            org_id=org_id, actor_id=str(user.id), action="member.role", target_id=str(member.id)
        )
    )
    await session.commit()
    return MemberOut(user_id=str(member.id), org_id=str(org_id), role=membership.role)


async def _keep_owner(session: AsyncSession, org_id: uuid.UUID) -> None:
    owners = await session.scalar(
        select(func.count())
        .select_from(Membership)
        .where(
            Membership.org_id == org_id,
            Membership.role == Role.owner,
        )
    )
    if owners is None or owners <= 1:
        raise HTTPException(status_code=409, detail="organization must retain an owner")


@router.delete("/orgs/{org_id}/members/{user_id}", status_code=204)
async def remove_member(
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> None:
    await session.execute(select(Organization).where(Organization.id == org_id).with_for_update())
    actor = await require_role(session, user, org_id, Role.admin)
    member = await session.get(Membership, (user_id, org_id))
    if member is None:
        raise HTTPException(status_code=404, detail="member not found")
    if member.role == Role.owner:
        if actor.role != Role.owner:
            raise HTTPException(status_code=403, detail="only owners may remove owners")
        await _keep_owner(session, org_id)
    await session.delete(member)
    session.add(
        AuditEvent(
            org_id=org_id, actor_id=str(user.id), action="member.remove", target_id=str(user_id)
        )
    )
    await session.commit()


@router.post("/projects/{project_id}/annotation-keys", status_code=201)
async def issue_annotation_key(
    project_id: uuid.UUID,
    payload: KeyIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> IssuedKeyOut:
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    await require_role(session, user, project.org_id, Role.admin)
    key, plaintext = build_api_key(
        org_id=project.org_id,
        scope=KeyScope.annotate,
        project_id=project.id,
        name=payload.name,
        expires_at=datetime.now(tz=UTC) + timedelta(days=payload.expires_in_days or 90),
    )
    session.add(key)
    await session.flush()
    session.add(
        AuditEvent(
            org_id=project.org_id,
            actor_id=str(user.id),
            action="key.issue.annotate",
            target_id=str(key.id),
        )
    )
    await session.commit()
    return IssuedKeyOut(
        id=str(key.id), key=plaintext, key_prefix=key.key_prefix, scope=key.scope, name=key.name
    )


@router.post("/orgs/{org_id}/admin-keys", status_code=201)
async def issue_admin_key(
    org_id: uuid.UUID,
    payload: AdminKeyIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> IssuedKeyOut:
    """The key an agent uses to read and to onboard products (see products.py)."""
    await require_role(session, user, org_id, Role.admin)
    key, plaintext = build_api_key(
        org_id=org_id,
        scope=KeyScope.admin,
        name=payload.name,
        expires_at=datetime.now(tz=UTC) + timedelta(days=payload.expires_in_days),
    )
    session.add(key)
    await session.flush()
    session.add(
        AuditEvent(
            org_id=org_id, actor_id=str(user.id), action="key.issue.admin", target_id=str(key.id)
        )
    )
    await session.commit()
    return IssuedKeyOut(
        id=str(key.id), key=plaintext, key_prefix=key.key_prefix, scope=key.scope, name=key.name
    )


@router.get("/orgs/{org_id}/audit-events")
async def audit_events(
    org_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, str]]:
    await require_role(session, user, org_id, Role.admin)
    rows = (
        await session.scalars(
            select(AuditEvent)
            .where(AuditEvent.org_id == org_id)
            .order_by(AuditEvent.created_at.desc())
            .limit(100)
        )
    ).all()
    return [
        {
            "action": row.action,
            "actor_id": row.actor_id,
            "target_id": row.target_id,
            "created_at": row.created_at.isoformat(),
        }
        for row in rows
    ]
