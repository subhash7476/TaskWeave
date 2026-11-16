import time
from pathlib import Path

import pytest

FAKE = Path(__file__).parent / "fake_claude.py"


@pytest.fixture
def fake_bin() -> str:
    """The stub CLI. The runner launches .py paths with the current interpreter."""
    return str(FAKE)


@pytest.fixture
def workspace(tmp_path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir()
    return ws


@pytest.fixture
def make_config(tmp_path, fake_bin, workspace):
    from taskweave_mcp.config import Config

    def factory(**overrides) -> Config:
        values = dict(workspace=workspace, claude_bin=fake_bin, jobs_dir=tmp_path / "jobs")
        values.update(overrides)
        return Config(**values)

    return factory


def job_entries(jobs_dir) -> list[str]:
    """The names in the jobs folder, sorted, without the server's own heartbeat file.

    A manager's watchdog writes the heartbeat (through a sibling temp file) a moment after the manager
    starts and every few seconds after that, whether or not a job exists. A test that asserts a refused
    submit created nothing must use this, or it fails whenever the heartbeat lands first.
    """
    from taskweave_mcp.cancel_requests import HEARTBEAT_FILE

    own = {HEARTBEAT_FILE, HEARTBEAT_FILE + ".tmp"}
    return sorted(p.name for p in Path(jobs_dir).iterdir() if p.name not in own)


def wait_for(predicate, timeout=20.0, interval=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False
