"""ClickHouse access: schema, event sink (batcher side), query executor (API side).

`events` schema per PRD §8.4 — every column exists from the first event
(traffic_class included, populated by issue #4). ReplacingMergeTree keyed on
(org_id, project_id, timestamp, event_id) makes re-inserted event UUIDs
collapse: at-least-once delivery upstream, exactly-once counts downstream
(queries read FINAL).
"""

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any, Self

import clickhouse_connect
from clickhouse_connect.driver.client import Client

from oriflux.config import Settings
from oriflux.models.api_metrics import ApiMinuteRow
from oriflux.models.events import EnrichedEvent

EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS events (
    event_id UUID,
    timestamp DateTime64(3, 'UTC'),
    org_id LowCardinality(String),
    project_id LowCardinality(String),
    source_type LowCardinality(String),
    event_name LowCardinality(String),
    visitor_hash String,
    session_id String,
    user_pseudo_id String,
    tenant_id String,
    url_path String,
    referrer String,
    utm_source String,
    utm_medium String,
    utm_campaign String,
    utm_term String,
    utm_content String,
    country LowCardinality(String),
    region LowCardinality(String),
    city String,
    asn UInt32,
    device LowCardinality(String),
    os LowCardinality(String),
    browser LowCardinality(String),
    locale LowCardinality(String),
    traffic_class LowCardinality(String),
    class_reason LowCardinality(String),
    value Float64,
    props String
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(timestamp)
ORDER BY (org_id, project_id, timestamp, event_id)
TTL toDateTime(timestamp) + INTERVAL 13 MONTH
"""

# One source of truth for the column set: the EnrichedEvent model. Only the
# DDL above repeats it (ClickHouse types can't be derived from annotations).
API_MINUTELY_DDL = """
CREATE TABLE IF NOT EXISTS api_minutely (
    entry_id UUID,
    timestamp_min DateTime('UTC'),
    org_id LowCardinality(String),
    project_id LowCardinality(String),
    source_id LowCardinality(String),
    endpoint String,
    method LowCardinality(String),
    status_code UInt16,
    status_class LowCardinality(String),
    consumer_id String,
    country LowCardinality(String),
    asn UInt32,
    count UInt64,
    bytes_in UInt64,
    bytes_out UInt64,
    latency_bucket_ms Array(Float64),
    latency_counts Array(UInt64)
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(timestamp_min)
ORDER BY (org_id, project_id, timestamp_min, entry_id)
TTL timestamp_min + INTERVAL 13 MONTH
"""

# Accounting state contains only connector-scoped pseudonymous subscription IDs.
# Latest state must survive raw TTL; historical changes have a five-year TTL.
_SUBSCRIPTION_COLUMNS = [
    "event_id",
    "timestamp",
    "org_id",
    "project_id",
    "currency",
    "subscription",
    "value",
    "terminal",
]
_SUBSCRIPTION_SCHEMA = """
    event_id UUID, timestamp DateTime64(3, 'UTC'),
    org_id LowCardinality(String), project_id LowCardinality(String),
    currency LowCardinality(String), subscription String, value Float64, terminal UInt8 DEFAULT 0
"""
SUBSCRIPTION_HISTORY_DDL = f"""
CREATE TABLE IF NOT EXISTS subscription_history ({_SUBSCRIPTION_SCHEMA})
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(timestamp)
ORDER BY (org_id, project_id, timestamp, event_id)
TTL toDateTime(timestamp) + INTERVAL 5 YEAR
"""
SUBSCRIPTION_STATE_DDL = f"""
CREATE TABLE IF NOT EXISTS subscription_state_v2 ({_SUBSCRIPTION_SCHEMA})
ENGINE = ReplacingMergeTree(timestamp)
ORDER BY (org_id, project_id, currency, subscription, value, terminal)
"""
DAILY_ROLLUPS_DDL = """
CREATE TABLE IF NOT EXISTS daily_rollups (
    day Date, org_id LowCardinality(String), project_id LowCardinality(String),
    metric LowCardinality(String), currency LowCardinality(String),
    value Float64, refreshed_at DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(refreshed_at)
PARTITION BY toYYYYMM(day)
ORDER BY (org_id, project_id, day, metric, currency)
TTL day + INTERVAL 5 YEAR
"""

_COLUMNS = list(EnrichedEvent.model_fields)
_PROPS_INDEX = _COLUMNS.index("props")  # props is JSON-encoded to a String column
_API_COLUMNS = list(ApiMinuteRow.model_fields)


def get_client(settings: Settings) -> Client:
    return clickhouse_connect.get_client(
        host=settings.clickhouse_host,
        port=settings.clickhouse_port,
        username=settings.clickhouse_user,
        password=settings.clickhouse_password,
        database=settings.clickhouse_database,
        # Never hang forever on a half-open socket (ClickHouse restart under
        # the batcher, 2026-08-21): a stuck insert froze the api batcher for
        # two days without a single exception.
        connect_timeout=10,
        autogenerate_session_id=False,
        send_receive_timeout=settings.clickhouse_timeout_s,
    )


def ensure_schema(client: Client) -> None:
    client.command(EVENTS_DDL)
    client.command(API_MINUTELY_DDL)
    client.command(SUBSCRIPTION_HISTORY_DDL)
    client.command(
        "ALTER TABLE subscription_history ADD COLUMN IF NOT EXISTS terminal UInt8 DEFAULT 0"
    )
    client.command(SUBSCRIPTION_STATE_DDL)
    client.command(DAILY_ROLLUPS_DDL)
    # Columns added after first ship (idempotent — CREATE IF NOT EXISTS above
    # only covers fresh installs): Web Vitals numeric payload (#23).
    client.command("ALTER TABLE events ADD COLUMN IF NOT EXISTS value Float64")
    # explainable bot classification (#21)
    client.command(
        "ALTER TABLE events ADD COLUMN IF NOT EXISTS class_reason LowCardinality(String)"
    )


def wait_for_clickhouse(settings: Settings, *, attempts: int = 30, delay_s: float = 2.0) -> Client:
    last_error: Exception | None = None
    for _ in range(attempts):
        client = None
        try:
            client = get_client(settings)
            client.command("SELECT 1")
            return client
        except Exception as exc:  # noqa: BLE001 — any startup error means "not ready yet"
            last_error = exc
            # Close the failed attempt's client: a bare retry loop leaks a
            # socket per attempt, which is exactly what compounds the FD
            # exhaustion once the process is already near its open-file limit.
            if client is not None:
                with suppress(Exception):  # best-effort cleanup of the failed attempt
                    client.close()
            time.sleep(delay_s)
    raise RuntimeError(f"ClickHouse unreachable after {attempts} attempts") from last_error


_JOB_CLIENT: Client | None = None


def shared_job_clickhouse(settings: Settings) -> Client:
    """One process-wide ClickHouse client for the scheduled worker jobs,
    created once and reused across runs.

    Creating (and dropping) a client per job run — evaluate_alerts every 60 s —
    leaked CLOSE_WAIT sockets to ClickHouse: our endpoint is HTTP, so
    clickhouse_connect shares the default pool manager and Client.close() is a
    no-op, so the keep-alive connection the server eventually drops is never
    closed on our side and lingers as a dead FD until the worker hits its
    open-file limit (Errno 24). One long-lived client — exactly what the
    batcher already uses and why the batcher stays flat — reuses the
    connection and self-heals, keeping the worker's FD count flat.
    """
    global _JOB_CLIENT
    if _JOB_CLIENT is None:
        _JOB_CLIENT = wait_for_clickhouse(settings)
    return _JOB_CLIENT


@contextmanager
def clickhouse_session(settings: Settings) -> Iterator[Client]:
    """Yield the shared, long-lived job ClickHouse client.

    Kept as a context manager so the jobs' call sites are unchanged; it
    deliberately does NOT close the client on exit — recreating/closing a
    client per run is precisely what leaked sockets. See shared_job_clickhouse.
    """
    yield shared_job_clickhouse(settings)


class ClickHouseSink:
    """EventSink implementation used by the batcher."""

    def __init__(self, client: Client) -> None:
        self._client = client

    def insert(self, events: list[EnrichedEvent]) -> None:
        rows = []
        for event in events:
            row = [getattr(event, column) for column in _COLUMNS]
            row[_PROPS_INDEX] = json.dumps(event.props)
            rows.append(row)
        self._client.insert("events", rows, column_names=_COLUMNS)
        states = [
            [
                event.event_id,
                event.timestamp,
                event.org_id,
                event.project_id,
                event.props["currency"],
                event.props["subscription"],
                event.value,
                int(bool(event.props.get("terminal", False))),
            ]
            for event in events
            if event.event_name == "mrr_snapshot"
        ]
        if states:
            # ACK only after all three inserts succeed. Retrying is idempotent.
            self._client.insert("subscription_history", states, column_names=_SUBSCRIPTION_COLUMNS)
            self._client.insert("subscription_state_v2", states, column_names=_SUBSCRIPTION_COLUMNS)


class ApiMinutelySink:
    """Sink for the api-metrics batcher (same dedup scheme as events)."""

    def __init__(self, client: Client) -> None:
        self._client = client

    def insert(self, rows: list[ApiMinuteRow]) -> None:
        data = [[getattr(row, column) for column in _API_COLUMNS] for row in rows]
        self._client.insert("api_minutely", data, column_names=_API_COLUMNS)


class ClickHouseExecutor:
    """QueryExecutor implementation used by the API service."""

    def __init__(self, client: Client) -> None:
        self._client = client

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(shared_job_clickhouse(settings))

    def execute(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        result = self._client.query(
            sql,
            parameters=params,
            settings={
                "max_execution_time": 20,
                "max_result_rows": 10_000,
                "max_result_bytes": 16_000_000,
                "result_overflow_mode": "throw",
                "max_memory_usage": 512_000_000,
                "max_threads": 2,
            },
        )
        return [dict(zip(result.column_names, row, strict=True)) for row in result.result_rows]
