#!/usr/bin/env python3
"""Restore a development stack into disposable stores; never modifies the source."""

import argparse
import json
import subprocess
import time
import uuid
from pathlib import Path


def run(args, **kw):
    return subprocess.run(args, check=True, capture_output=True, **kw).stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="oriflux-dev")
    args = parser.parse_args()
    compose = [
        "docker",
        "compose",
        "-f",
        str(Path(__file__).parent / "docker-compose.yml"),
        "-p",
        args.project,
        "exec",
        "-T",
    ]
    names = [
        "ofx-restore-pg-" + uuid.uuid4().hex[:8],
        "ofx-restore-ch-" + uuid.uuid4().hex[:8],
    ]
    pg, ch = names

    def source_ch(query):
        return run(
            [
                *compose,
                "clickhouse",
                "clickhouse-client",
                "--user",
                "oriflux",
                "--password",
                "oriflux-dev",
                "--database",
                "oriflux",
                "--query",
                query,
            ]
        )

    def target_ch(query, data=None):
        return run(
            ["docker", "exec", "-i", ch, "clickhouse-client", "--query", query],
            input=data,
        )

    try:
        run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                pg,
                "-e",
                "POSTGRES_PASSWORD=restore-local-only",
                "postgres:16",
            ]
        )
        run(["docker", "run", "-d", "--name", ch, "clickhouse/clickhouse-server:24.8"])
        for _ in range(60):
            try:
                run(["docker", "exec", pg, "pg_isready", "-U", "postgres"])
                target_ch("SELECT 1")
                break
            except subprocess.CalledProcessError:
                time.sleep(1)
        else:
            raise RuntimeError("isolated restore stores failed to start")
        dump = run(
            [*compose, "postgres", "pg_dump", "-U", "oriflux", "-d", "oriflux", "-Fc"]
        )
        run(
            [
                "docker",
                "exec",
                "-i",
                pg,
                "pg_restore",
                "-U",
                "postgres",
                "-d",
                "postgres",
                "--no-owner",
                "--no-privileges",
                "--exit-on-error",
            ],
            input=dump,
        )
        sql = "SELECT version_num FROM alembic_version"
        expected = run(
            [
                *compose,
                "postgres",
                "psql",
                "-U",
                "oriflux",
                "-d",
                "oriflux",
                "-Atc",
                sql,
            ]
        )
        actual = run(["docker", "exec", pg, "psql", "-U", "postgres", "-Atc", sql])
        assert expected == actual, "Alembic revision differs"
        tables = (
            run(
                [
                    *compose,
                    "postgres",
                    "psql",
                    "-U",
                    "oriflux",
                    "-d",
                    "oriflux",
                    "-Atc",
                    "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename",
                ]
            )
            .decode()
            .splitlines()
        )
        for table in tables:
            query = f'SELECT count(*) FROM "{table}"'
            expected = run(
                [
                    *compose,
                    "postgres",
                    "psql",
                    "-U",
                    "oriflux",
                    "-d",
                    "oriflux",
                    "-Atc",
                    query,
                ]
            )
            actual = run(
                ["docker", "exec", pg, "psql", "-U", "postgres", "-Atc", query]
            )
            assert expected == actual, f"PostgreSQL count differs: {table}"
        target_ch("CREATE DATABASE oriflux")
        ch_tables = [
            "events",
            "api_minutely",
            "daily_rollups",
            "subscription_history",
            "subscription_state_v2",
        ]
        for table in ch_tables:
            ddl = source_ch(
                f"SHOW CREATE TABLE {table} FORMAT TabSeparatedRaw"
            ).decode()
            target_ch(ddl)
            data = source_ch(f"SELECT * FROM {table} FORMAT Native")
            target_ch(f"INSERT INTO oriflux.{table} FORMAT Native", data)
            expected = source_ch(f"SELECT count() FROM {table} FINAL")
            actual = target_ch(f"SELECT count() FROM oriflux.{table} FINAL")
            assert expected == actual, f"ClickHouse count differs: {table}"
        print(
            json.dumps(
                {
                    "postgres_tables": len(tables),
                    "clickhouse_tables": len(ch_tables),
                    "restore": "verified",
                }
            )
        )
    finally:
        for name in names:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)


if __name__ == "__main__":
    main()
