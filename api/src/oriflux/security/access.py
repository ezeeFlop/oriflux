"""Request-local project boundary, propagated into executor threads by asyncio."""

from contextvars import ContextVar

project_scope: ContextVar[str | None] = ContextVar("project_scope", default=None)
