"""The README, the checksum generator and scripts/ must agree on every release asset."""

import importlib.util
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The release steps moved from the README to docs/maintainers/releasing.md (review item 2.2).
README = (ROOT / "docs" / "maintainers" / "releasing.md").read_text(encoding="utf-8")


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


assets = load("release_assets")


def line_starting(prefix: str) -> str:
    return next(line.strip() for line in README.splitlines() if line.strip().startswith(prefix))


def test_the_readme_release_command_lists_every_asset_in_order():
    tokens = shlex.split(line_starting("gh release create vX.Y.Z "))
    start = tokens.index("vX.Y.Z") + 1
    end = tokens.index("--repo")
    assert tokens[start:end] == assets.release_assets("X.Y.Z")


def test_the_readme_checksum_command_uses_the_same_inputs():
    tokens = shlex.split(line_starting("python scripts/make_checksums.py "))
    assert tokens[2:] == assets.checksum_inputs("X.Y.Z")
    assert assets.CHECKSUM_FILE not in tokens


def test_every_installer_file_named_by_the_list_exists():
    for name in assets.INSTALLER_FILES:
        assert (ROOT / name).is_file(), name
    assert (ROOT / "scripts" / "make_checksums.py").is_file()
