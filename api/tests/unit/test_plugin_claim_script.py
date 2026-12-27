"""Seam: the plugin script that redeems a claim and writes the ingest keys.

It runs in an agent's shell, so its output lands in a conversation: it must
never print a key, never write one to a file git would publish, and never
spend the single-use claim when it already knows it cannot store the result.
"""

import json
import stat
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[3] / "mcp/claude_code_plugin/skills/onboard/scripts/claim-keys.sh"
WEB, API = "ofx_ing_web-KEY_1", "ofx_ing_api-KEY_2"
CLAIM = "ofx_claim_abc-DEF_123"


class Oriflux:
    def __init__(self) -> None:
        self.status = 200
        self.body: dict[str, object] = {
            "keys": {"web": WEB, "api": API},
            "endpoint": "https://in.example.test",
        }
        self.calls: list[tuple[str, str | None]] = []
        self.url = ""


@pytest.fixture
def oriflux() -> Iterator[Oriflux]:
    state = Oriflux()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            state.calls.append((self.path, self.headers.get("Authorization")))
            payload = json.dumps(state.body, separators=(",", ":")).encode()
            self.send_response(state.status)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: object) -> None: ...

    server = HTTPServer(("127.0.0.1", 0), Handler)
    state.url = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state
    server.shutdown()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text(".env\n")
    return tmp_path


def run(
    oriflux: Oriflux, env_file: Path, *options: str, claim: str = CLAIM
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["bash", str(SCRIPT), "--api", oriflux.url, "--env-file", str(env_file), *options],
        input=claim,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert "ofx_ing_" not in result.stdout + result.stderr
    return result


def test_it_writes_the_keys_and_prints_only_names(oriflux: Oriflux, repo: Path) -> None:
    env = repo / ".env"
    result = run(oriflux, env)
    assert result.returncode == 0, result.stderr
    assert env.read_text().splitlines() == [
        f"ORIFLUX_WEB_KEY={WEB}",
        f"ORIFLUX_API_KEY={API}",
        "ORIFLUX_ENDPOINT=https://in.example.test",
    ]
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert oriflux.calls == [("/api/v1/products/claim", f"Bearer {CLAIM}")]
    assert "ORIFLUX_WEB_KEY" in result.stdout


def test_it_fills_empty_variables_and_keeps_the_rest(oriflux: Oriflux, repo: Path) -> None:
    env = repo / ".env"
    env.write_text("A=1\nORIFLUX_API_KEY=\nexport ORIFLUX_WEB_KEY=''\nB=2")
    assert run(oriflux, env).returncode == 0
    assert env.read_text().splitlines() == [
        "A=1",
        "B=2",
        f"ORIFLUX_WEB_KEY={WEB}",
        f"ORIFLUX_API_KEY={API}",
        "ORIFLUX_ENDPOINT=https://in.example.test",
    ]


def test_the_front_end_prefix_applies_to_public_variables_only(
    oriflux: Oriflux, repo: Path
) -> None:
    env = repo / ".env"
    assert run(oriflux, env, "--web-prefix", "VITE_").returncode == 0
    assert env.read_text().splitlines() == [
        f"VITE_ORIFLUX_WEB_KEY={WEB}",
        "VITE_ORIFLUX_ENDPOINT=https://in.example.test",
        f"ORIFLUX_API_KEY={API}",
        "ORIFLUX_ENDPOINT=https://in.example.test",
    ]


def test_a_single_surface_writes_a_single_key(oriflux: Oriflux, repo: Path) -> None:
    oriflux.body = {"keys": {"api": API}, "endpoint": "https://in.example.test"}
    assert run(oriflux, repo / ".env").returncode == 0
    assert "WEB_KEY" not in (repo / ".env").read_text()


def test_a_file_git_would_publish_is_refused_before_the_claim_is_spent(
    oriflux: Oriflux, repo: Path
) -> None:
    result = run(oriflux, repo / "config.env")
    assert result.returncode != 0
    assert "git" in result.stderr
    assert oriflux.calls == []
    assert not (repo / "config.env").exists()


def test_an_ignored_but_tracked_file_is_refused(oriflux: Oriflux, repo: Path) -> None:
    (repo / ".env").write_text("A=1\n")
    subprocess.run(["git", "-C", str(repo), "add", "-f", ".env"], check=True)
    assert run(oriflux, repo / ".env").returncode != 0
    assert oriflux.calls == []


def test_existing_keys_are_kept_unless_replacement_is_requested(
    oriflux: Oriflux, repo: Path
) -> None:
    env = repo / ".env"
    env.write_text("ORIFLUX_API_KEY=ofx_ing_old\n")
    refused = run(oriflux, env)
    assert refused.returncode != 0
    assert oriflux.calls == []
    assert env.read_text() == "ORIFLUX_API_KEY=ofx_ing_old\n"
    assert run(oriflux, env, "--replace").returncode == 0
    assert "ofx_ing_old" not in env.read_text()


@pytest.mark.parametrize("status", [401, 500])
def test_a_refused_claim_leaves_the_file_alone(oriflux: Oriflux, repo: Path, status: int) -> None:
    oriflux.status = status
    (repo / ".env").write_text("A=1\n")
    result = run(oriflux, repo / ".env")
    assert result.returncode != 0
    assert (repo / ".env").read_text() == "A=1\n"


def test_anything_but_a_claim_is_refused_without_a_request(oriflux: Oriflux, repo: Path) -> None:
    result = run(oriflux, repo / ".env", claim='ofx_adm_x"\nurl = "http://evil.test')
    assert result.returncode != 0
    assert oriflux.calls == []


def test_a_claim_is_never_sent_in_clear_text(oriflux: Oriflux, repo: Path) -> None:
    oriflux.url = "http://oriflux.example.test"
    result = run(oriflux, repo / ".env")
    assert result.returncode != 0
    assert "https" in result.stderr


def test_an_unexpected_endpoint_is_not_written(oriflux: Oriflux, repo: Path) -> None:
    oriflux.body = {"keys": {"api": API}, "endpoint": "https://x.test/$(touch pwned)"}
    assert run(oriflux, repo / ".env").returncode != 0
    assert not (repo / ".env").exists()


def test_replacing_one_surface_keeps_the_other_surface_key(oriflux: Oriflux, repo: Path) -> None:
    env = repo / ".env"
    env.write_text("VITE_ORIFLUX_WEB_KEY=ofx_ing_site\nORIFLUX_API_KEY=ofx_ing_old\n")
    oriflux.body = {"keys": {"api": API}, "endpoint": "https://in.example.test"}
    assert run(oriflux, env, "--replace").returncode == 0
    assert env.read_text().splitlines() == [
        "VITE_ORIFLUX_WEB_KEY=ofx_ing_site",
        f"ORIFLUX_API_KEY={API}",
        "ORIFLUX_ENDPOINT=https://in.example.test",
    ]
