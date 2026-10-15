#!/usr/bin/env python3
"""Read-only Swarm preflight and build/health verification; never changes a stack."""

import argparse
import json
import os
import subprocess
import time
import urllib.request

SERVICES = [
    "oriflux_api",
    "oriflux_ingest",
    "oriflux_workers",
    "oriflux_web",
    "oriflux_landing",
]


DEADLINE = None


def run(args, **kwargs):
    budget = 30 if DEADLINE is None else max(1, min(30, DEADLINE - time.monotonic()))
    return subprocess.run(args, timeout=budget, **kwargs)


def inspect(host):
    output = run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            host,
            "docker service inspect " + " ".join(SERVICES),
        ],
        check=True,
        capture_output=True,
    )
    return json.loads(output.stdout)


def worker_exec(node, command):
    """Some Swarm nodes expose Docker through passwordless sudo only."""
    result = run(
        ["ssh", "-o", "BatchMode=yes", node, command], capture_output=True
    )
    if result.returncode and b"permission denied" in result.stderr.lower():
        result = run(
            ["ssh", "-o", "BatchMode=yes", node, "sudo -n " + command],
            capture_output=True,
        )
    if result.returncode:
        raise RuntimeError("worker health command unavailable on its current node")
    return json.loads(result.stdout)


def preflight(host):
    for service in inspect(host):
        spec = service["Spec"]
        if spec["Name"] not in {"oriflux_api", "oriflux_ingest"}:
            continue
        container = spec["TaskTemplate"]["ContainerSpec"]
        args = container.get("Args", []) + container.get("Command", [])
        env = dict(
            item.split("=", 1) for item in container.get("Env", []) if "=" in item
        )
        if len(env.get("ORIFLUX_JWT_SECRET", "").encode()) < 32:
            raise RuntimeError(
                f"{spec['Name']}: ORIFLUX_JWT_SECRET must contain at least 32 bytes; rotate it first"
            )
        if "--no-proxy-headers" not in args:
            raise RuntimeError(
                f"{spec['Name']}: stack command missing --no-proxy-headers"
            )
        if not (
            env.get("ORIFLUX_TRUSTED_PROXY_HOSTS")
            or env.get("ORIFLUX_TRUSTED_PROXY_CIDRS")
        ):
            raise RuntimeError(
                f"{spec['Name']}: trusted proxies not configured; update stack first"
            )
    print("Swarm configuration preflight passed")


def verify(host, build_id, timeout):
    global DEADLINE
    DEADLINE = time.monotonic() + timeout
    targets = [
        (
            os.getenv("ORIFLUX_VERIFY_API", "https://api.oriflux.sponge-theory.dev"),
            "/version",
        ),
        (
            os.getenv("ORIFLUX_VERIFY_INGEST", "https://in.oriflux.sponge-theory.dev"),
            "/version",
        ),
        (
            os.getenv("ORIFLUX_VERIFY_WEB", "https://app.oriflux.sponge-theory.dev"),
            "/version.json",
        ),
        (
            os.getenv("ORIFLUX_VERIFY_LANDING", "https://oriflux.sponge-theory.dev"),
            "/version.json",
        ),
    ]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            for base, path in targets:
                with urllib.request.urlopen(
                    base + path + "?build=" + build_id, timeout=10
                ) as response:
                    if json.load(response).get("build_id") != build_id:
                        raise RuntimeError("build not yet visible")
                with urllib.request.urlopen(base + "/healthz", timeout=10) as response:
                    if json.load(response).get("status") != "ok":
                        raise RuntimeError("health not ready")
            for service in inspect(host):
                spec = service["Spec"]
                state = service.get("UpdateStatus", {}).get("State", "completed")
                if state != "completed":
                    raise RuntimeError(f"{spec['Name']}: rollout {state}")
                expected = spec.get("Mode", {}).get("Replicated", {}).get("Replicas", 1)
                result = run(
                    [
                        "ssh",
                        "-o",
                        "BatchMode=yes",
                        host,
                        "docker service ps --filter desired-state=running --format '{{.CurrentState}}' "
                        + spec["Name"],
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                running = sum(
                    line.startswith("Running ") for line in result.stdout.splitlines()
                )
                if running != expected:
                    raise RuntimeError("replicas not ready")
            # Workers have no public route: verify their running container too.
            task_ids = run(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    host,
                    "docker service ps --no-trunc --filter desired-state=running -q oriflux_workers",
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.split()
            for task_id in task_ids:
                task = json.loads(
                    run(
                        [
                            "ssh",
                            "-o",
                            "BatchMode=yes",
                            host,
                            "docker inspect " + task_id,
                        ],
                        check=True,
                        capture_output=True,
                    ).stdout
                )[0]
                node = run(
                    [
                        "ssh",
                        "-o",
                        "BatchMode=yes",
                        host,
                        "docker node inspect --format '{{.Description.Hostname}}' "
                        + task["NodeID"],
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                container = task["Status"]["ContainerStatus"]["ContainerID"]
                import shlex

                code = (
                    "import json,urllib.request; "
                    "print(json.dumps({p:json.load(urllib.request.urlopen('http://localhost:8000/'+p, timeout=10)) "
                    "for p in ['version','healthz']}))"
                )
                result = worker_exec(
                    node,
                    "docker exec " + shlex.quote(container) + " python -c " + shlex.quote(code),
                )
                if (
                    result["version"].get("build_id") != build_id
                    or result["healthz"].get("status") != "ok"
                ):
                    raise RuntimeError("worker build/health not ready")
            if not task_ids:
                raise RuntimeError("worker task not found")
            print(
                "Rollout verified: API, ingest, web and landing build IDs; all application replicas running"
            )
            return
        except Exception:
            time.sleep(5)
    raise RuntimeError(
        "rollout verification timed out; inspect service health before retrying"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--build-id")
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    try:
        host = os.getenv("ORIFLUX_DEPLOY_SSH", "spt-node3")
        preflight(host)
        if not args.preflight:
            if not args.build_id:
                raise RuntimeError("--build-id required")
            verify(host, args.build_id, args.timeout)
    except Exception as exc:
        # Service names/status only, never print captured Docker env or URLs.
        print(f"Deployment check failed: {exc}")
        raise SystemExit(1) from None
