"""Release safety checks must fail before any image is published."""

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def rollout():
    path = Path(__file__).resolve().parents[3] / "deploy" / "verify-rollout.py"
    spec = importlib.util.spec_from_file_location("rollout", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def service(*, secret="a" * 64, proxy="tasks.proxy", args=None):
    return {
        "Spec": {
            "Name": "oriflux_api",
            "TaskTemplate": {
                "ContainerSpec": {
                    "Args": ["--no-proxy-headers"] if args is None else args,
                    "Env": [f"ORIFLUX_JWT_SECRET={secret}", f"ORIFLUX_TRUSTED_PROXY_HOSTS={proxy}"],
                }
            },
        }
    }


@pytest.mark.parametrize(
    "change, message",
    [
        ({"secret": "short-test-only"}, "at least 32 bytes"),
        ({"proxy": ""}, "trusted proxies not configured"),
        ({"args": []}, "missing --no-proxy-headers"),
    ],
)
def test_preflight_rejects_insecure_stack(rollout, monkeypatch, change, message):
    monkeypatch.setattr(rollout, "inspect", lambda host: [service(**change)])
    with pytest.raises(RuntimeError, match=message):
        rollout.preflight("unused")


def test_preflight_accepts_configured_stack_without_printing_secrets(rollout, monkeypatch, capsys):
    monkeypatch.setattr(rollout, "inspect", lambda host: [service()])
    rollout.preflight("unused")
    output = capsys.readouterr().out
    assert "preflight passed" in output
    assert "a" * 64 not in output


def test_worker_check_uses_existing_sudo_access_only_when_required(rollout, monkeypatch):
    from subprocess import CompletedProcess

    calls = []

    def run(args, **kwargs):
        calls.append(args[-1])
        if len(calls) == 1:
            return CompletedProcess(args, 1, b"", b"permission denied: docker.sock")
        return CompletedProcess(args, 0, b'{"healthz":{"status":"ok"}}', b"")

    monkeypatch.setattr(rollout, "run", run)
    assert rollout.worker_exec("node", "docker exec container check")["healthz"]["status"] == "ok"
    assert calls == ["docker exec container check", "sudo -n docker exec container check"]
