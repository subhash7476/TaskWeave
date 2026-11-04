"""The public releases repository's pages (review item 3.1): complete, linked, and nothing private."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


pr = load("prepare_public_repo", ROOT / "scripts" / "prepare_public_repo.py")
guides = load("_guide_rules", ROOT / "tests" / "test_guides.py")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    dest = tmp_path_factory.mktemp("public")
    return dest, pr.build(dest)


def test_the_published_set_is_the_user_pages_only(built):
    dest, published = built
    assert {"README.md", "EULA.md", "CHANGELOG.md", "docs/reference.md", "docs/guides/README.md",
            "docs/guides/02-install-taskweave.md", "docs/permission-modes.md",
            "docs/chatgpt-tunnel.md"} <= set(published)
    files = {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()}
    assert files == set(published)
    for private in ("docs/architecture", "docs/maintainers", "docs/review", "docs/release", "src", "tests", "scripts"):
        assert not any(f.startswith(private) for f in files), private
    assert "CLAUDE.md" not in files and "LICENSE" not in files


def test_every_link_and_anchor_resolves_in_the_public_layout(built):
    dest, published = built
    assert pr.check(dest, published) == []
    # The guide checker agrees, page by page.
    for page in published:
        path = dest / page
        assert guides.check_links(path.read_text(encoding="utf-8"), path) == [], page


def test_links_to_unpublished_pages_become_plain_text(built):
    dest, _ = built
    reference = (dest / "docs" / "reference.md").read_text(encoding="utf-8")
    for title in pr.MAINTAINER_SECTIONS:
        assert f"## {title}" not in reference, title
    assert "## Troubleshooting" in reference and "## Install" in reference
    assert "maintainers/releasing.md" not in reference
    assert "[docs/chatgpt-tunnel.md](chatgpt-tunnel.md)" in reference  # a published page keeps its link
    guide = (dest / "docs" / "guides" / "02-install-taskweave.md").read_text(encoding="utf-8")
    assert "../../README.md" not in guide


def test_nothing_points_at_the_private_repository(built):
    dest, published = built
    for page in published:
        text = (dest / page).read_text(encoding="utf-8")
        assert "github.com/subhash7476/TaskWeave/" not in text, page


def test_the_slug_rules_match_the_guide_checker():
    for heading in ("⚠️ Security, read this first", "Use with Claude Desktop (stdio)", "`taskweave doctor` and you",
                    "Step 3: Install, configure and start the tunnel client", "Windows: a profile [x](y) is not found"):
        assert pr.slugify(heading) == guides.slugify(heading)


def test_the_rewrite_handles_relative_paths_both_ways():
    pages = {"README.md": "docs/reference.md", "docs/guides/a.md": "docs/guides/a.md", "EULA.md": "EULA.md"}
    assert pr.rewrite("[r](../../README.md#install)", "docs/guides/a.md", pages) == "[r](../reference.md#install)"
    assert pr.rewrite("[g](docs/guides/a.md)", "README.md", pages) == "[g](guides/a.md)"
    assert pr.rewrite("[e](EULA.md)", "README.md", pages) == "[e](../EULA.md)"
    assert pr.rewrite("[x](docs/architecture/y.md)", "README.md", pages) == "x"
    assert pr.rewrite("[s](#same-page)", "README.md", pages) == "[s](#same-page)"
    assert pr.rewrite("[w](https://example.com/a.md)", "README.md", pages) == "[w](https://example.com/a.md)"
    assert pr.rewrite("```\n[x](docs/architecture/y.md)\n```\n", "README.md", pages).count("architecture") == 1


def test_the_command_refuses_a_folder_that_is_not_a_clone(tmp_path):
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "prepare_public_repo.py"), str(tmp_path)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 2 and "not a clone" in result.stderr
    assert list(tmp_path.iterdir()) == []


def test_the_command_writes_into_a_clone(tmp_path):
    (tmp_path / ".git").mkdir()
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "prepare_public_repo.py"), str(tmp_path)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "README.md").read_text(encoding="utf-8").startswith("# TaskWeave")
    assert re.search(r"Wrote \d+ pages", result.stdout)
