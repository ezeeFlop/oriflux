"""Create-if-missing helpers shared by every onboarding path: the operator's
`oriflux.add_product` command and the administration-key API."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from oriflux.db.models import Project, Source, SourceType


async def ensure_project(
    session: AsyncSession, org_id: uuid.UUID, slug: str, name: str
) -> tuple[Project, bool]:
    """The org's project with this slug, and whether it was just created.
    The row lock serializes concurrent runs, so sources are never doubled."""
    project = await session.scalar(
        select(Project).where(Project.org_id == org_id, Project.slug == slug).with_for_update()
    )
    if project is not None:
        return project, False
    project = Project(org_id=org_id, slug=slug, name=name)
    session.add(project)
    await session.flush()
    return project, True


async def ensure_source(
    session: AsyncSession, project: Project, source_type: SourceType, name: str
) -> tuple[Source, bool]:
    """The project's oldest source of this type, and whether it was just created."""
    source = await session.scalar(
        select(Source)
        .where(Source.project_id == project.id, Source.type == source_type)
        .order_by(Source.created_at)
        .limit(1)
    )
    if source is not None:
        return source, False
    source = Source(project_id=project.id, type=source_type, name=name)
    session.add(source)
    await session.flush()
    return source, True
