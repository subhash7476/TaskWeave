"""The container image (review item 4.4): pinned, unprivileged, no baked-in secrets, token required."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = (ROOT / "packaging" / "docker" / "Dockerfile").read_text(encoding="utf-8")
DOCS = (ROOT / "docs" / "docker.md").read_text(encoding="utf-8")


def instructions() -> list[str]:
    joined = re.sub(r"\\\n\s*", " ", DOCKERFILE)
    return [line.strip() for line in joined.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def test_versions_are_pinned_and_dependencies_follow_the_constraints():
    assert re.search(r"^ARG CLAUDE_CODE_VERSION=\d+\.\d+\.\d+$", DOCKERFILE, re.M)
    assert "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" in DOCKERFILE
    assert re.search(r"^FROM node:22-bookworm-slim$", DOCKERFILE, re.M)
    assert "-c /tmp/taskweave/constraints.txt" in DOCKERFILE


def test_it_runs_as_an_unprivileged_user():
    users = [line for line in instructions() if line.startswith("USER ")]
    assert users == ["USER taskweave"]
    cmd_index = next(i for i, line in enumerate(instructions()) if line.startswith("CMD "))
    user_index = next(i for i, line in enumerate(instructions()) if line.startswith("USER "))
    assert user_index < cmd_index


def test_no_secret_is_baked_into_the_image():
    for line in instructions():
        if line.startswith(("ENV ", "ARG ")):
            assert not re.search(r"(TOKEN|_KEY|SECRET|PASSWORD)\s*=", line, re.I), line
    assert "TASKWEAVE_MAX_PERMISSION_MODE=read_only" in DOCKERFILE


def test_it_serves_http_on_all_interfaces_which_needs_the_token():
    assert 'CMD ["taskweave", "--transport", "http", "--host", "0.0.0.0", "--port", "8080"]' in DOCKERFILE
    assert "-e TASKWEAVE_AUTH_TOKEN" in DOCS and "-p 127.0.0.1:8080:8080" in DOCS


def test_the_build_context_holds_only_the_wheel_and_the_constraints():
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    patterns = [p for p in ignore if not p.startswith("#") and p not in ("Only", "constraints.txt", "and")]
    assert "*" in ignore and "!constraints.txt" in ignore and "!dist/taskweave_mcp-*-py3-none-any.whl" in ignore
    assert patterns


def test_the_docs_say_how_to_sign_in_and_never_to_publish_the_control_center():
    assert "ANTHROPIC_API_KEY" in DOCS and "never publish it" in DOCS
