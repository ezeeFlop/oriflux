"""Threshold-rule evaluation (issue #11; Celery since #16).

Runs as a 60 s Celery beat task (oriflux.workers.celery_app), which
resolved the asyncio deviation noted on #11. The evaluation path is the
point and it is registry-only: rule → typed QueryRequest →
build_query → executor. Never bespoke SQL.

State machine per rule:
  breach, no open event   → create alert_event, notify "firing" (once)
  breach, open event      → silent (dedup while the breach persists)
  no breach, open event   → resolve the event, notify "resolved" (once)
"""

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from oriflux.db.models import AlertCondition, AlertEvent, AlertRule
from oriflux.query.engine import build_query
from oriflux.query.models import QueryRequest

logger = logging.getLogger(__name__)

EVALUATION_INTERVAL_S = 60


class QueryExecutor(Protocol):
    def execute(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]: ...


class Notifier(Protocol):
    def notify(self, rule: AlertRule, *, kind: str, value: float, extra: str = "") -> object: ...


class Evaluator:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        executor: QueryExecutor,
        notifier: Notifier,
    ) -> None:
        self._session_factory = session_factory
        self._executor = executor
        self._notifier = notifier

    def _evaluate(self, rule: AlertRule, now: datetime) -> float:
        request = QueryRequest.model_validate(
            {
                "metric": rule.metric,
                "filters": rule.filters,
                "period": {
                    "start": now - timedelta(minutes=rule.window_minutes),
                    "end": now,
                },
            }
        )
        sql, params = build_query(request, org_id=str(rule.org_id))
        rows = self._executor.execute(sql, params)
        value = rows[0]["value"] if rows else None
        return float(value) if value is not None else 0.0

    def _notify(self, rule: AlertRule, kind: str, value: float) -> dict[str, str]:
        try:
            result = self._notifier.notify(rule, kind=kind, value=value)
            return result if isinstance(result, dict) else {}
        except Exception:  # noqa: BLE001 — retained in the outbox for retry
            logger.error("alert notification failed (rule %s, %s)", rule.id, kind)
            return {"transport": "failed"}

    async def deliver_pending(self, *, now: datetime, deadline: float) -> None:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(AlertEvent, AlertRule)
                    .join(AlertRule, AlertRule.id == AlertEvent.rule_id)
                    .where(
                        or_(
                            AlertEvent.firing_notified_at.is_(None),
                            AlertEvent.resolved_at.is_not(None)
                            & AlertEvent.resolved_notified_at.is_(None),
                        )
                    )
                    .order_by(AlertEvent.notification_attempt_at.asc().nullsfirst())
                    .limit(100)
                )
            ).all()
            for event, rule in rows:
                if time.monotonic() >= deadline:
                    break
                event.notification_attempt_at = now
                await session.commit()
                for kind, field in (
                    ("firing", "firing_notified_at"),
                    ("resolved", "resolved_notified_at"),
                ):
                    if getattr(event, field) is not None or (
                        kind == "resolved" and not event.resolved_at
                    ):
                        continue
                    ledger = dict(event.delivery_status or {})
                    pending_rule = AlertRule(
                        id=rule.id,
                        name=rule.name,
                        metric=rule.metric,
                        condition=rule.condition,
                        threshold=rule.threshold,
                        window_minutes=rule.window_minutes,
                        slack_webhook_url=(
                            None
                            if ledger.get(f"{kind}:webhook") in {"sent", "disabled"}
                            else rule.slack_webhook_url
                        ),
                        email=(
                            None
                            if ledger.get(f"{kind}:email") in {"sent", "disabled"}
                            else rule.email
                        ),
                    )
                    value = event.resolved_value if kind == "resolved" else event.value
                    results = await asyncio.to_thread(
                        self._notify,
                        pending_rule,
                        kind,
                        event.value if value is None else value,
                    )
                    ledger.update(
                        {f"{kind}:{channel}": status for channel, status in results.items()}
                    )
                    event.delivery_status = ledger
                    delivered = all(status in {"sent", "disabled"} for status in results.values())
                    if delivered:
                        setattr(event, field, now)
                    await session.commit()
                    if not delivered:
                        break

    async def run_once(self, *, now: datetime, max_seconds: float = 50) -> None:
        started = time.monotonic()
        async with self._session_factory() as session:
            rules = (
                (
                    await session.execute(
                        select(AlertRule)
                        .where(AlertRule.enabled)
                        .order_by(AlertRule.last_evaluated_at.asc().nullsfirst())
                        .limit(100)
                    )
                )
                .scalars()
                .all()
            )
            for rule in rules:
                if time.monotonic() - started >= max_seconds / 2:
                    break
                rule.last_evaluated_at = now
                await session.commit()
                try:
                    value = await asyncio.to_thread(self._evaluate, rule, now)
                except Exception:  # noqa: BLE001 — one bad rule must not stop the rest
                    logger.exception("evaluation failed for rule %s", rule.id)
                    continue

                open_event = (
                    await session.execute(
                        select(AlertEvent).where(
                            AlertEvent.rule_id == rule.id,
                            AlertEvent.resolved_at.is_(None),
                        )
                    )
                ).scalar_one_or_none()
                breached = (
                    value > rule.threshold
                    if rule.condition == AlertCondition.gt
                    else value < rule.threshold
                )

                if breached and open_event is None:
                    session.add(
                        AlertEvent(rule_id=rule.id, org_id=rule.org_id, value=value, fired_at=now)
                    )
                    await session.commit()
                elif not breached and open_event is not None:
                    open_event.resolved_at = now
                    open_event.resolved_value = value
                    await session.commit()

        await self.deliver_pending(now=now, deadline=started + max_seconds)
