import json
import os
import socket
import subprocess
import sys

import httpx
import pytest
from conftest import wait_for
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from taskweave_mcp import httpapp

TOKEN = "t0ken-" + "x" * 30


# ---------------------------------------------------------------- unit: guards and middleware

@pytest.mark.parametrize("host,expected", [
    ("127.0.0.1", True), ("::1", True), ("[::1]", True), ("localhost", True),
    ("0.0.0.0", False), ("::", False), ("192.168.1.5", False), ("example.com", False),
])
def test_is_loopback(host, expected):
    assert httpapp.is_loopback(host) is expected


def test_validate_requires_token():
    assert httpapp.validate_http_settings("127.0.0.1", None)
    assert httpapp.validate_http_settings("127.0.0.1", "")
    assert "non-loopback" in httpapp.validate_http_settings("0.0.0.0", None)[0]
    assert httpapp.validate_http_settings("127.0.0.1", "short")
    assert httpapp.validate_http_settings("0.0.0.0", TOKEN) == []


async def _echo_app(scope, receive, send):
    if scope["type"] == "http":
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


@pytest.mark.parametrize("headers,status", [
    ({}, 401),
    ({"Authorization": "Bearer wrong"}, 401),
    ({"Authorization": "Bearer "}, 401),
    ({"Authorization": TOKEN}, 401),  # no scheme
    ({"Authorization": f"Basic {TOKEN}"}, 401),
    ({"Authorization": f"Bearer {TOKEN}x"}, 401),
    ({"Authorization": f"Bearer {TOKEN}"}, 200),
    ({"Authorization": f"bearer {TOKEN}"}, 200),
])
async def test_middleware(headers, status):
    app = httpapp.BearerAuthMiddleware(_echo_app, TOKEN)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/mcp", headers=headers)
    assert r.status_code == status
    if status == 401:
        assert r.headers["www-authenticate"] == "Bearer"
        assert TOKEN not in r.text


def test_middleware_rejects_empty_token():
    with pytest.raises(ValueError):
        httpapp.BearerAuthMiddleware(_echo_app, "")


def test_middleware_uses_constant_time_compare(monkeypatch):
    calls = []
    real = httpapp.hmac.compare_digest
    monkeypatch.setattr(httpapp.hmac, "compare_digest", lambda a, b: calls.append(1) or real(a, b))
    import asyncio

    async def go():
        app = httpapp.BearerAuthMiddleware(_echo_app, TOKEN)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            await c.post("/", headers={"Authorization": "Bearer nope"})
            await c.post("/")

    asyncio.run(go())
    assert len(calls) == 2


# ---------------------------------------------------------------- CLI startup guards

def run_cli(args, env_extra, tmp_path, fake_bin, workspace):
    env = dict(os.environ)
    env.pop("CLAUDE_BRIDGE_AUTH_TOKEN", None)
    env.pop("TASKWEAVE_AUTH_TOKEN", None)
    env.update({"TASKWEAVE_WORKSPACE": str(workspace), "TASKWEAVE_CLAUDE_BIN": fake_bin,
                "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs")})
    env.update(env_extra)
    return subprocess.run([sys.executable, "-m", "taskweave_mcp", *args], env=env,
                          capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_http_refuses_to_start_without_token(host, tmp_path, fake_bin, workspace):
    p = run_cli(["--transport", "http", "--host", host, "--port", "0"], {}, tmp_path, fake_bin, workspace)
    assert p.returncode == 2
    assert "TASKWEAVE_AUTH_TOKEN is required" in p.stderr


def test_http_refuses_short_token_and_never_echoes_it(tmp_path, fake_bin, workspace):
    p = run_cli(["--transport", "http"], {"TASKWEAVE_AUTH_TOKEN": "shorty"}, tmp_path, fake_bin, workspace)
    assert p.returncode == 2
    assert "at least" in p.stderr and "shorty" not in p.stderr


# ---------------------------------------------------------------- end to end over real HTTP

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def http_server(tmp_path, fake_bin, workspace):
    port = free_port()
    env = dict(os.environ)
    env.update({"TASKWEAVE_WORKSPACE": str(workspace), "TASKWEAVE_CLAUDE_BIN": fake_bin,
                "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"), "TASKWEAVE_AUTH_TOKEN": TOKEN})
    proc = subprocess.Popen(
        [sys.executable, "-m", "taskweave_mcp", "--transport", "http", "--port", str(port)],
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    url = f"http://127.0.0.1:{port}/mcp"

    def up():
        try:
            return httpx.post(url, timeout=2).status_code == 401
        except httpx.HTTPError:
            return False

    ready = wait_for(up, 60, 0.3)
    if not ready:
        proc.kill()
        pytest.fail("HTTP server did not start: " + proc.stderr.read().decode(errors="replace"))
    yield url
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    proc.stdout.close()
    proc.stderr.close()


def test_server_rejects_unauthenticated_requests(http_server):
    assert httpx.post(http_server, json={}).status_code == 401
    r = httpx.post(http_server, headers={"Authorization": "Bearer nope"}, json={})
    assert r.status_code == 401


async def test_authenticated_round_trip_over_http(http_server):
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with streamablehttp_client(http_server, headers=headers) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            names = {t.name for t in (await session.list_tools()).tools}
            assert "start_research_job" in names
            r = await session.call_tool("start_research_job", {"prompt": "hi"})
            job_id = json.loads(r.content[0].text)["job_id"]
            import asyncio
            for _ in range(200):
                st = json.loads((await session.call_tool("check_research_job", {"job_id": job_id})).content[0].text)
                if st["status"] == "completed":
                    break
                await asyncio.sleep(0.1)
            res = json.loads((await session.call_tool("get_research_result", {"job_id": job_id})).content[0].text)
            assert res["report"] == "BRIDGE_JOB_OK"


async def test_wrong_token_cannot_connect(http_server):
    with pytest.raises(BaseException) as caught:  # noqa: B017 - anyio wraps the 401 in an ExceptionGroup
        async with streamablehttp_client(http_server, headers={"Authorization": "Bearer wrong"}) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
    assert "401 Unauthorized" in repr(caught.value)
