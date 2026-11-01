"""Provider-neutral result fields (R7) and the optional viewer deep link (R8)."""

import json
import os

import pytest

from taskweave_mcp.config import Config, ConfigError, ProviderSettings, load_config
from taskweave_mcp.jobs import JobManager
from taskweave_mcp.providers import catalog
from taskweave_mcp.server import _watch_url
from taskweave_mcp.settings import fields
from conftest import FAKE, wait_for
from echo_provider import EchoProvider

ECHO_STUB = os.path.join(os.path.dirname(__file__), "fake_echo_cli.py")


@pytest.fixture
def echo():
    with catalog.registered(EchoProvider):
        yield


@pytest.fixture
def managers():
    created = []

    def make(cfg):
        m = JobManager(cfg, poll_interval=0.05)
        created.append(m)
        return m

    yield make
    for m in created:
        m.close()


def two_providers(make_config):
    return make_config(
        providers=("claude", "echo"),
        provider_settings={"echo": ProviderSettings(bin=ECHO_STUB)},
    )


def result_when_done(m, job_id):
    assert wait_for(lambda: m.get_status(job_id)["status"] not in ("queued", "running"), 20)
    return m.get_result(job_id)


def key_names(value):
    """Every mapping key anywhere in a result."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from key_names(item)
    elif isinstance(value, list):
        for item in value:
            yield from key_names(item)


# ------------------------------------------------------------------ R7: provider-neutral outcomes


def test_claude_error_envelope_keeps_alias_and_adds_a_neutral_code(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_IS_ERROR", "1")
    m = managers(make_config())
    result = result_when_done(m, m.submit("x")["job_id"])
    assert result["status"] == "failed"
    assert result["reason"] == "claude_reported_error"  # unchanged for existing clients
    assert result["error_code"] == "provider_reported_error"
    assert result["metadata"]["error_code"] == "provider_reported_error"
    assert result["metadata"]["session_id"] == "fake-session-id"
    assert result["metadata"]["claude_session_id"] == "fake-session-id"  # deprecated alias


def test_non_claude_error_envelope_is_neutral(make_config, managers, monkeypatch, echo):
    monkeypatch.setenv("ECHO_CLI_FAIL", "1")
    monkeypatch.setenv("ECHO_CLI_FAIL_EXIT", "0")  # an error envelope with a successful exit
    m = managers(two_providers(make_config))
    result = result_when_done(m, m.submit("x", provider="echo")["job_id"])
    assert result["status"] == "failed"
    assert result["reason"] == "echo_reported_error"
    assert result["error_code"] == "provider_reported_error"
    assert result["metadata"]["error_code"] == "provider_reported_error"
    assert "claude_session_id" not in result["metadata"]
    assert not [key for key in key_names(result) if key.lower().startswith("claude")]


def test_successful_job_has_no_error_code(make_config, managers):
    m = managers(make_config())
    result = result_when_done(m, m.submit("x")["job_id"])
    assert result["status"] == "completed"
    assert result["error_code"] is None
    assert result["metadata"]["error_code"] is None


# ------------------------------------------------------------------ R8: viewer deep link


def config_env(tmp_path, **overrides):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    env = {
        "TASKWEAVE_WORKSPACE": str(ws),
        "TASKWEAVE_CLAUDE_BIN": str(FAKE),
        "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"),
    }
    env.update(overrides)
    return env


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8765",
    "http://127.0.0.1:8765/",
    "https://localhost:8765",
    "http://[::1]:8765",
])
def test_valid_viewer_urls_are_normalized(tmp_path, url):
    cfg = load_config(config_env(tmp_path, TASKWEAVE_VIEWER_URL=url))
    assert cfg.viewer_url == url.rstrip("/")


@pytest.mark.parametrize("url", [
    "http://example.com:8765",
    "http://10.0.0.5:8765",
    "ftp://127.0.0.1:8765",
    "http://127.0.0.1:8765/viewer",
    "http://127.0.0.1:8765/?profile=a",
    "http://127.0.0.1:8765/#jobs",
    "http://user:secret@127.0.0.1:8765",
    "127.0.0.1:8765",
])
def test_non_loopback_or_non_bare_viewer_urls_are_rejected(tmp_path, url):
    with pytest.raises(ConfigError, match="TASKWEAVE_VIEWER_URL"):
        load_config(config_env(tmp_path, TASKWEAVE_VIEWER_URL=url))


def test_no_viewer_url_means_no_watch_link():
    assert _watch_url(None, "a" * 32) is None


def test_watch_link_uses_the_viewer_hash_form():
    job_id = "a" * 32
    assert _watch_url("http://127.0.0.1:8765", job_id) == f"http://127.0.0.1:8765/#{job_id}"
    assert _watch_url("http://127.0.0.1:8765/", job_id) == f"http://127.0.0.1:8765/#{job_id}"


def test_viewer_url_is_a_settings_field():
    assert "viewer_url" in {field.key for field in fields()}


def test_direct_config_keeps_the_optional_viewer_url(make_config):
    assert Config(**{**make_config().__dict__, "viewer_url": "http://127.0.0.1:8765"}).viewer_url == (
        "http://127.0.0.1:8765"
    )
