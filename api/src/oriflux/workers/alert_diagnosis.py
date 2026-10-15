"""Optional alert diagnosis runs on the background queue, after urgent delivery."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from oriflux.ai.explain import ChatGateway, QueryExecutor, explain_movement
from oriflux.db.models import AlertEvent, AlertRule


async def diagnose_alerts(
    factory: async_sessionmaker[AsyncSession], executor: QueryExecutor, gateway: ChatGateway
) -> int:
    if not gateway.enabled:
        return 0
    count = 0
    async with factory() as session:
        rows = (
            await session.execute(
                select(AlertEvent, AlertRule)
                .join(AlertRule, AlertRule.id == AlertEvent.rule_id)
                .where(
                    AlertEvent.diagnosis_attempted_at.is_(None),
                    AlertEvent.fired_at >= datetime.now(tz=UTC) - timedelta(days=1),
                )
                .order_by(AlertEvent.fired_at)
                .limit(5)
            )
        ).all()
        for event, rule in rows:
            event.diagnosis_attempted_at = datetime.now(tz=UTC)
            await session.commit()
            if not rule.project_id:
                continue
            event.diagnosis = (
                await explain_movement(
                    gateway,
                    executor,
                    org_id=str(event.org_id),
                    project_id=str(rule.project_id),
                    metric=rule.metric,
                    window=(
                        event.fired_at - timedelta(minutes=rule.window_minutes),
                        event.fired_at,
                    ),
                    headline=(
                        f"{rule.metric}: {event.value} "
                        f"(threshold {rule.condition} {rule.threshold})"
                    ),
                )
            )[:4096] or None
            await session.commit()
            count += 1
    return count
