"""Rebuild replaceable daily totals through the shared typed query registry.

The rolling raw window is rebuilt, so late events and duplicate delivery do
not accumulate errors. Expired raw days are left untouched in the archive.
Run manually with `python -m oriflux.workers.rollups` after an upgrade.
"""

import asyncio
import calendar
from datetime import UTC, datetime, timedelta

from clickhouse_connect.driver.client import Client
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from oriflux.config import get_settings
from oriflux.db import create_engine, create_session_factory
from oriflux.db.models import Project
from oriflux.query.engine import build_query
from oriflux.query.models import Filter, Period, QueryRequest
from oriflux.query.registry import ARCHIVE_METRICS
from oriflux.storage.clickhouse import ClickHouseExecutor, clickhouse_session, ensure_schema


async def rebuild_daily_rollups(
    factory: async_sessionmaker[AsyncSession], client: Client, *, now: datetime
) -> int:
    # Keep a safety margin inside the 13-month raw TTL: rebuilding a partially
    # expired boundary day would overwrite its correct historical total.
    end = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    months = end.year * 12 + end.month - 1 - 13
    year, month_index = divmod(months, 12)
    start = end.replace(
        year=year,
        month=month_index + 1,
        day=min(end.day, calendar.monthrange(year, month_index + 1)[1]),
    )
    start += timedelta(days=1)  # oldest complete day inside the raw TTL
    executor = ClickHouseExecutor(client)
    async with factory() as session:
        projects = (await session.execute(select(Project))).scalars().all()
    written = 0
    for project in projects:
        for metric in sorted(ARCHIVE_METRICS):
            request = QueryRequest(
                metric=metric,
                dimensions=["currency"] if metric == "revenue" else [],
                filters=[Filter(dimension="project_id", op="eq", value=str(project.id))],
                granularity="day",
                period=Period(start=start, end=end),
            )
            sql, params = build_query(request, org_id=str(project.org_id))
            rows = await asyncio.to_thread(executor.execute, sql, params)
            archived = request.model_copy(update={"resolution": "daily"})
            old_sql, old_params = build_query(archived, org_id=str(project.org_id))
            old = await asyncio.to_thread(executor.execute, old_sql, old_params)
            present = {(row["bucket"].date(), row.get("currency", "")) for row in rows}
            rows.extend(
                {**row, "value": 0}
                for row in old
                if (row["bucket"].date(), row.get("currency", "")) not in present
            )
            data = [
                [
                    row["bucket"].date(),
                    str(project.org_id),
                    str(project.id),
                    metric,
                    row.get("currency", ""),
                    row["value"],
                    now,
                ]
                for row in rows
            ]
            if data:
                await asyncio.to_thread(
                    client.insert,
                    "daily_rollups",
                    data,
                    column_names=[
                        "day",
                        "org_id",
                        "project_id",
                        "metric",
                        "currency",
                        "value",
                        "refreshed_at",
                    ],
                )
                written += len(data)
    return written


def run_rollups() -> int:
    settings = get_settings()
    with clickhouse_session(settings) as client:
        ensure_schema(client)

        async def run() -> int:
            engine = create_engine(settings)
            try:
                return await rebuild_daily_rollups(
                    create_session_factory(engine), client, now=datetime.now(tz=UTC)
                )
            finally:
                await engine.dispose()

        return asyncio.run(run())


if __name__ == "__main__":
    print(f"daily rollups written: {run_rollups()}")
