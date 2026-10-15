"""Alert rules CRUD (issue #11) — org-scoped, RBAC-guarded.

Admins manage rules; viewers read rules and events. Rule metric/filters
are validated by dry-compiling a registry query at save time, so a rule
that stores successfully can always be evaluated. Webhook URLs pass SSRF
validation (PRD §9). The dashboard UI for this arrives with issue #7.
"""

import asyncio
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import delete, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from oriflux.api.deps import get_current_user, get_session, require_read_org, require_role
from oriflux.db.models import AlertCondition, AlertEvent, AlertRule, Project, Role, User
from oriflux.query.models import Filter, QueryRequest
from oriflux.security.access import project_scope
from oriflux.security.ssrf import validate_public_url

router = APIRouter(prefix="/api/v1", tags=["alerts"])


class AlertRuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    metric: str
    filters: list[Filter] = Field(default_factory=list)
    condition: AlertCondition
    threshold: float = Field(allow_inf_nan=False)
    window_minutes: int = Field(default=5, ge=1, le=1440)
    slack_webhook_url: str | None = Field(default=None, max_length=1024)
    email: str | None = Field(default=None, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AlertRuleOut(BaseModel):
    id: str
    name: str
    metric: str
    filters: list[dict[str, Any]]
    condition: AlertCondition
    threshold: float = Field(allow_inf_nan=False)
    window_minutes: int
    slack_webhook_url: str | None
    email: str | None
    enabled: bool


class AlertRulePatch(BaseModel):
    name: str | None = None
    threshold: float | None = None
    window_minutes: int | None = Field(default=None, ge=1, le=1440)
    enabled: bool | None = None
    email: str | None = Field(default=None, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    slack_webhook_url: str | None = Field(default=None, max_length=1024)

    @field_validator("name", "threshold", "window_minutes", "enabled")
    @classmethod
    def no_explicit_null(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("this field cannot be null")
        return value


class AlertEventOut(BaseModel):
    id: str
    rule_id: str
    rule_name: str
    # the rule's scope, so the UI can link an event to its project (#47)
    project_id: str | None
    metric: str
    value: float
    fired_at: datetime
    resolved_at: datetime | None
    resolved_value: float | None = None
    diagnosis: str | None = None
    delivery_status: dict[str, str] | None = None


def _validate_rule(payload: AlertRuleIn) -> None:
    try:
        # dry-compile through the registry: same schema as /api/v1/query
        QueryRequest.model_validate(
            {
                "metric": payload.metric,
                "filters": [f.model_dump() for f in payload.filters],
                "period": {"start": "2026-01-01T00:00:00Z", "end": "2026-01-02T00:00:00Z"},
            }
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if payload.slack_webhook_url is not None:
        try:
            validate_public_url(payload.slack_webhook_url)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


def _out(rule: AlertRule) -> AlertRuleOut:
    return AlertRuleOut(
        id=str(rule.id),
        name=rule.name,
        metric=rule.metric,
        filters=rule.filters,
        condition=rule.condition,
        threshold=rule.threshold,
        window_minutes=rule.window_minutes,
        slack_webhook_url=rule.slack_webhook_url,
        email=rule.email,
        enabled=rule.enabled,
    )


@router.post("/orgs/{org_id}/alert-rules", status_code=201)
async def create_rule(
    org_id: uuid.UUID,
    payload: AlertRuleIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> AlertRuleOut:
    await require_role(session, user, org_id, Role.admin)
    _validate_rule(payload)
    # scope column derived from the filters so alert events can deep-link
    # back to their project (#47)
    project_id = next(
        (
            uuid.UUID(str(f.value))
            for f in payload.filters
            if f.dimension == "project_id" and f.op == "eq" and isinstance(f.value, str)
        ),
        None,
    )
    if project_id:
        project = await session.get(Project, project_id)
        if project is None or project.org_id != org_id:
            raise HTTPException(status_code=404, detail="project not found")
    rule = AlertRule(
        org_id=org_id,
        project_id=project_id,
        name=payload.name,
        metric=payload.metric,
        filters=[f.model_dump() for f in payload.filters],
        condition=payload.condition,
        threshold=payload.threshold,
        window_minutes=payload.window_minutes,
        slack_webhook_url=payload.slack_webhook_url,
        email=payload.email,
    )
    session.add(rule)
    await session.commit()
    return _out(rule)


@router.get("/orgs/{org_id}/alert-rules")
async def list_rules(
    org_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[AlertRuleOut]:
    await require_role(session, user, org_id, Role.viewer)
    rules = (
        (await session.execute(select(AlertRule).where(AlertRule.org_id == org_id))).scalars().all()
    )
    return [_out(r) for r in rules]


async def _rule_for_admin(session: AsyncSession, user: User, rule_id: uuid.UUID) -> AlertRule:
    rule = await session.get(AlertRule, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="rule not found")
    await require_role(session, user, rule.org_id, Role.admin)
    return rule


@router.patch("/alert-rules/{rule_id}")
async def patch_rule(
    rule_id: uuid.UUID,
    payload: AlertRulePatch,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> AlertRuleOut:
    rule = await _rule_for_admin(session, user, rule_id)
    changes = payload.model_dump(exclude_unset=True)
    try:
        candidate = AlertRuleIn.model_validate(
            {
                **{field: getattr(rule, field) for field in AlertRuleIn.model_fields},
                **changes,
            }
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="invalid rule fields") from exc
    _validate_rule(candidate)
    for field, value in changes.items():
        setattr(rule, field, value)
    await session.commit()
    return _out(rule)


@router.delete("/alert-rules/{rule_id}", status_code=204)
async def delete_rule(
    rule_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> None:
    rule = await _rule_for_admin(session, user, rule_id)
    await session.execute(delete(AlertEvent).where(AlertEvent.rule_id == rule.id))
    await session.delete(rule)
    await session.commit()


@router.get(
    "/orgs/{org_id}/alert-events",
    operation_id="get_alerts",
    summary="Alert events (firing/resolved) for the organization",
)
async def list_events(
    org_id: uuid.UUID,
    caller_org: str = Depends(require_read_org),
    session: AsyncSession = Depends(get_session),
) -> list[AlertEventOut]:
    if str(org_id) != caller_org:
        raise HTTPException(status_code=403, detail="organization mismatch")
    rows = (
        await session.execute(
            select(AlertEvent, AlertRule.name, AlertRule.project_id, AlertRule.metric)
            .join(AlertRule, AlertRule.id == AlertEvent.rule_id)
            .where(AlertEvent.org_id == org_id)
            .where(
                AlertRule.project_id == uuid.UUID(project_scope.get())
                if project_scope.get()
                else true()
            )
            .order_by(AlertEvent.fired_at.desc())
            .limit(100)
        )
    ).all()
    return [
        AlertEventOut(
            id=str(event.id),
            rule_id=str(event.rule_id),
            rule_name=rule_name,
            project_id=str(project_id) if project_id is not None else None,
            metric=metric,
            value=event.value,
            fired_at=event.fired_at,
            resolved_at=event.resolved_at,
            resolved_value=event.resolved_value,
            diagnosis=event.diagnosis,
            delivery_status=event.delivery_status,
        )
        for event, rule_name, project_id, metric in rows
    ]


@router.post("/alert-rules/{rule_id}/test")
async def test_rule_channels(
    rule_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    from oriflux.alerting.notify import AlertNotifier

    rule = await _rule_for_admin(session, user, rule_id)
    if not rule.email and not rule.slack_webhook_url:
        raise HTTPException(status_code=422, detail="configure an email or webhook first")
    return await asyncio.to_thread(
        AlertNotifier(request.app.state.settings).notify,
        rule,
        kind="test",
        value=rule.threshold,
        extra="Delivery test requested from settings.",
    )
