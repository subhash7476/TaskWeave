"""One-command TaskWeave installer. Standard library only.

It runs before TaskWeave exists on the machine, so it must never import `taskweave_mcp`. The
`install.ps1` (Windows) and `install.sh` (macOS, Linux) shims find a Python 3.10+ and call this file.

Steps: ask once for the End User License Agreement (EULA.md; --accept-eula for scripts), find the release
wheel (a file you pass with --wheel, the one TaskWeave wheel next to this file, or the latest release
downloaded over HTTPS from the public releases repository and checked against GitHub's SHA-256; --gh uses
the GitHub CLI instead, for a private repository), create a virtual environment, install the wheel with
the tested dependency versions (constraints.txt), write a starter settings profile (an existing settings
file is never touched), run `taskweave doctor`, and open the control center. It does not start the MCP
server or run a job.

    python scripts/taskweave_install.py [--wheel FILE] [--tag TAG] [--root DIR] [--workspace DIR]
                                        [--profile NAME] [--accept-eula] [--gh]
                                        [--send-report | --no-send-report]

Every install writes install-report.json in the install folder: the system, the Python and TaskWeave
versions and which steps worked, with no paths, names or file contents. It is sent to the maintainer only
when the user says yes and an endpoint is configured (REPORT_URL, empty in this release).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

# Releases are downloaded from a public, releases-only repository (review item 3.1): no GitHub account,
# no `gh` and no repository invite are needed. The source repository stays private.
PUBLIC_REPO = "subhash7476/taskweave-releases"
REPO = PUBLIC_REPO
GITHUB_API = "https://api.github.com"
USER_AGENT = "taskweave-installer"
DOWNLOAD_PAGE = f"https://github.com/{PUBLIC_REPO}/releases/latest"
EULA_NAME = "EULA.md"
EULA_VERSION = "2026-11-03-draft"  # change it whenever EULA.md changes, so people accept the new text
EULA_URL = f"https://github.com/{PUBLIC_REPO}/blob/main/{EULA_NAME}"
INSTALL_RECORD = "install.json"  # in the install root: what this installer did, for updates and uninstall
# When no Python 3.10+ is found, install.ps1 and install.sh fetch Astral's uv and let it install a private
# Python into the install root (review item 3.2; release-plan rule D9 was changed for this). uv comes from
# PyPI, pinned by version and SHA-256 per system; these values are the single source, and
# tests/test_uv_bootstrap.py fails when either shim disagrees. Source: https://pypi.org/pypi/uv/0.13.4/json
UV_VERSION = "0.13.4"
UV_PYTHON = "3.12"
UV_WHEELS = {
    "windows-x64": (
        "https://files.pythonhosted.org/packages/2f/b9/b526eab6c72eacc705a58378f6850fde046b28c86fed01bd42da61367c6b/uv-0.13.4-py3-none-win_amd64.whl",
        "b2ff80397273fff0e02c20eacae6882834c811827d6fc08f658db156fe754386",
    ),
    "windows-arm64": (
        "https://files.pythonhosted.org/packages/7c/f7/4d5fa89d3d10ff6a84e547ef6e02c45b2f2d50e66682da778acf60db63f1/uv-0.13.4-py3-none-win_arm64.whl",
        "deffa5a4afdb48f3e44fb26e80377d256b330ddcad0373daff4b54f6162b43a4",
    ),
    "macos-x64": (
        "https://files.pythonhosted.org/packages/21/f2/0cb77a1ae43959772f8f7873eb1f4061907fbb1694ce55c79b231f639b1d/uv-0.13.4-py3-none-macosx_10_12_x86_64.whl",
        "b4bbacea78c9db136cd2ec3147cbfd9ed910b4db5e1877109bd74d0e73bb2eaf",
    ),
    "macos-arm64": (
        "https://files.pythonhosted.org/packages/26/44/5a8733dd1b2e8d6f9cffd1ff6428a3e11dcc7e146a7657e32cfb8d9fb4a4/uv-0.13.4-py3-none-macosx_11_0_arm64.whl",
        "95f4eb2b991b53b50ec2b18ab612fca8ba1e7a75a47af0331fb8bcd21da3eb03",
    ),
    "linux-x64": (
        "https://files.pythonhosted.org/packages/4b/a1/de02c0913726728eca56ee258875cbba9c7b0572c63f494fd9f55c7852e3/uv-0.13.4-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
        "05e4332791b4d55b6dde8695b7fa6079b26991519f44760887c5dfbd5ca4fe53",
    ),
    "linux-arm64": (
        "https://files.pythonhosted.org/packages/f8/39/be14f051bf34a1822d634819890a2d0cba3b69101e633fb7b9f54d7b4020/uv-0.13.4-py3-none-manylinux_2_17_aarch64.manylinux2014_aarch64.musllinux_1_1_aarch64.whl",
        "e90ab42825587821096cb0d071e387468da38cfa22818c91f9c0b3c0453048e8",
    ),
}
MIN_PYTHON = (3, 10)
CONTROL_PORT = 8765
WHEEL_NAME = re.compile(r"^taskweave_mcp-[0-9][^/\\]*-py3-none-any\.whl$")
SHIM_SUFFIXES = (".cmd", ".bat", ".ps1")
CONSTRAINTS_NAME = "constraints.txt"  # the dependency versions the release was tested with
WHEELHOUSE_NAME = "wheelhouse"  # the dependency wheels an install bundle carries (offline install)
GNU_CHECKSUM = re.compile(r"^(?P<hex>[0-9a-fA-F]{64})[ \t]{1,2}\*?(?P<name>.+?)\s*$")
BSD_CHECKSUM = re.compile(r"^SHA256\s*\((?P<name>.+)\)\s*=\s*(?P<hex>[0-9a-fA-F]{64})\s*$", re.IGNORECASE)
SUMS_MISMATCH = (
    "The file does not match the checksum published with the release. Download it again. Do not install it."
)

NO_GH = (
    "--gh asks for the GitHub CLI (gh), but it was not found. Do one of these:\n"
    "  1. Run the installer without --gh (-Gh on Windows): it downloads the latest release over HTTPS.\n"
    f"  2. Download the release files from {DOWNLOAD_PAGE} into one folder, then run the\n"
    "     installer there with no arguments. It uses the wheel in that folder.\n"
    "  3. Install the GitHub CLI (https://cli.github.com), run `gh auth login`, then run this again.\n"
    "  4. Pass the wheel you downloaded with --wheel <path> (on Windows: -Wheel <path>)."
)
NO_NETWORK = (
    "Could not download TaskWeave from GitHub ({detail}). Do one of these:\n"
    f"  1. Download the release files from {DOWNLOAD_PAGE} in a browser into one folder,\n"
    "     then run the installer there with no arguments. It uses the wheel in that folder.\n"
    "  2. Check the internet connection (and HTTPS_PROXY if you are behind a proxy), then run this again.\n"
    "  3. Pass a wheel you already have with --wheel <path> (on Windows: -Wheel <path>)."
)
GH_NOT_SIGNED_IN = (
    "The GitHub CLI is installed but not signed in. You can:\n"
    "  1. Download the wheel and installer files from the repository's Releases page into one folder and\n"
    "     run the installer there with no arguments.\n"
    "  2. Run `gh auth login` (you need access to the private repository), then run this installer again.\n"
    "  3. Pass the wheel with --wheel <path> (on Windows: -Wheel <path>)."
)


WORKSPACE_NOTE = (
    "This folder is the TaskWeave workspace.\n"
    "TaskWeave jobs can read the files here. By default they cannot change them: editing needs a\n"
    "write mode that you allow in the control center's Settings (the permission cap).\n"
)


class InstallError(Exception):
    """A problem the user can act on; main() prints it without a traceback."""


def say(text: str) -> None:
    print(f"\n==> {text}", flush=True)


def note(text: str) -> None:
    print(text, flush=True)


# ------------------------------------------------------------------ small helpers


def _capture(cmd: Sequence[str], timeout: float = 60.0) -> subprocess.CompletedProcess:
    """Run a command and capture its output (never a shell, never inheriting stdin)."""
    try:
        return subprocess.run(
            list(cmd), capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
            encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InstallError(f"Could not run {cmd[0]!r}: {exc}") from None


def _stream(cmd: Sequence[str]) -> int:
    """Run a command with its output going straight to the terminal; return its exit code."""
    try:
        return subprocess.run(list(cmd), stdin=subprocess.DEVNULL).returncode
    except OSError as exc:
        raise InstallError(f"Could not run {cmd[0]!r}: {exc}") from None


def default_root() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "TaskWeave"
    return Path.home() / "taskweave"


def default_workspace() -> Path:
    return Path.home() / "TaskWeaveWorkspace"


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def venv_command(venv: Path, name: str) -> Path:
    return venv / ("Scripts/" + name + ".exe" if os.name == "nt" else "bin/" + name)


def toml_string(value: str) -> str:
    """A TOML string for a path: literal when possible (no backslash escaping), else an escaped one."""
    if "'" not in value and not any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return f"'{value}'"
    return json.dumps(value)  # a JSON string is a valid TOML basic string


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# ------------------------------------------------------------------ finding and checking the wheel


def parse_checksums(text: str) -> dict[str, str]:
    """Base name -> lowercase SHA-256 from GNU or BSD checksum text. Unparseable lines are ignored."""
    entries: dict[str, str] = {}
    for raw in text.lstrip("\ufeff").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = GNU_CHECKSUM.match(line) or BSD_CHECKSUM.match(line)
        if not match:
            continue
        name = match.group("name").strip()
        digest = match.group("hex").lower()
        if not name:
            continue
        if name in entries and entries[name] != digest:
            raise InstallError(
                f"The checksum file lists {name} twice with different checksums. Download it again."
            )
        entries[name] = digest
    return entries


def checksum_from_sums(wheel: Path) -> tuple[str | None, str | None]:
    """(expected SHA-256, the file it came from) for a wheel next to SHA256SUMS.txt.

    The second value is the sums file's name even when it has no line for the wheel, so the
    caller can say why nothing was verified. Both are None when the file is absent or unreadable.
    """
    sums = wheel.parent / "SHA256SUMS.txt"
    if not sums.is_file():
        return None, None
    try:
        text = sums.read_text(encoding="utf-8", errors="replace")
    except OSError:
        note(f"Note: {sums.name} could not be read; the file was not verified.")
        return None, None
    return parse_checksums(text).get(wheel.name), sums.name


def verify_wheel(path: Path, expected: str | None, mismatch: str | None = None,
                 source: str | None = None) -> None:
    """Stop on a SHA-256 mismatch. Without an expected value, say plainly that nothing was checked."""
    if not expected:
        if source:
            note(f"Note: {source} has no line for {path.name}, so the file was not verified.")
        else:
            note("Note: no SHA-256 was available for this file, so it was not verified.")
        return
    actual = sha256_of(path)
    if actual.lower() != expected.lower():
        raise InstallError(mismatch or (
            f"The SHA-256 of {path.name} does not match.\n  expected {expected.lower()}\n  found    {actual}\n"
            "The file was not installed. Download it again."
        ))
    note(f"SHA-256 verified ({actual[:12]}...).")


def fetch_wheel(repo: str, tag: str | None, dest: Path) -> tuple[Path, str | None]:
    """Download the wheel of a release (the latest one by default) with the GitHub CLI.

    Returns the file and the SHA-256 GitHub reports for it (None if GitHub gives none).
    """
    gh = shutil.which("gh")
    if not gh:
        raise InstallError(NO_GH)
    if _capture([gh, "auth", "status"]).returncode != 0:
        raise InstallError(GH_NOT_SIGNED_IN)
    endpoint = f"repos/{repo}/releases/" + (f"tags/{tag}" if tag else "latest")
    proc = _capture([gh, "api", endpoint])
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise InstallError(
            f"GitHub did not return the release ({detail[0] if detail else 'no details'}). "
            "Check that your account can see the repository and that a release exists."
        )
    try:
        release = json.loads(proc.stdout)
        assets = [a for a in release.get("assets", []) if WHEEL_NAME.match(str(a.get("name", "")))]
        tag_name = str(release["tag_name"])
    except (ValueError, KeyError, AttributeError):
        raise InstallError("GitHub returned a release this installer cannot read.") from None
    if len(assets) != 1:
        raise InstallError(
            f"Expected exactly one taskweave_mcp wheel on release {tag_name}, found {len(assets)}."
        )
    name = str(assets[0]["name"])
    digest = str(assets[0].get("digest") or "")
    expected = digest.split(":", 1)[1] if digest.lower().startswith("sha256:") else None
    dest.mkdir(parents=True, exist_ok=True)
    say(f"Downloading {name} from release {tag_name}")
    extras = [n for n in (CONSTRAINTS_NAME, EULA_NAME) if any(a.get("name") == n for a in release.get("assets", []))]
    patterns = [arg for n in (name, *extras) for arg in ("--pattern", n)]
    code = _stream([gh, "release", "download", tag_name, "--repo", repo, *patterns,
                    "--dir", str(dest), "--clobber"])
    wheel = dest / name
    if code != 0 or not wheel.is_file():
        raise InstallError(f"Downloading {name} failed (gh exit code {code}).")
    return wheel, expected


# ------------------------------------------------------------------ the public download (no gh needed)

MAX_ASSET_BYTES = 200_000_000


def _https_get(url: str, accept: str = "application/octet-stream", timeout: float = 60.0) -> bytes:
    """GET a public URL. urllib honours HTTPS_PROXY and the system's certificates. Never sends credentials."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https URLs only
        data = response.read(MAX_ASSET_BYTES + 1)
    if len(data) > MAX_ASSET_BYTES:
        raise InstallError(f"The download from {url} is larger than expected; it was not used.")
    return data


def _asset_digest(asset: dict) -> str | None:
    digest = str(asset.get("digest") or "")
    return digest.split(":", 1)[1].lower() if digest.lower().startswith("sha256:") else None


def fetch_release_https(repo: str, tag: str | None, dest: Path) -> tuple[Path, str | None]:
    """Download a release's wheel (and its constraints.txt and EULA) from a public GitHub repository.

    Returns the wheel and the SHA-256 GitHub reports for it. Files are checked against GitHub's own
    checksums as they arrive; a file whose checksum does not match is deleted and refused.
    """
    endpoint = f"{GITHUB_API}/repos/{repo}/releases/" + (f"tags/{tag}" if tag else "latest")
    try:
        release = json.loads(_https_get(endpoint, accept="application/vnd.github+json", timeout=30))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise InstallError(
                f"No {'release ' + tag if tag else 'published release'} was found at {repo}. Check the tag on "
                f"{DOWNLOAD_PAGE}, or download the files in a browser."
            ) from None
        if exc.code in (403, 429):
            raise InstallError(NO_NETWORK.format(detail="GitHub's download limit for this address was reached; "
                                                 "try again in an hour")) from None
        raise InstallError(NO_NETWORK.format(detail=f"HTTP {exc.code}")) from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise InstallError(NO_NETWORK.format(detail=str(reason))) from None
    try:
        assets = {str(a["name"]): a for a in release.get("assets", [])}
        tag_name = str(release["tag_name"])
    except (KeyError, TypeError, AttributeError):
        raise InstallError("GitHub returned a release this installer cannot read.") from None
    wheels = [name for name in assets if WHEEL_NAME.match(name)]
    if len(wheels) != 1:
        raise InstallError(f"Expected exactly one taskweave_mcp wheel on release {tag_name}, found {len(wheels)}.")
    dest.mkdir(parents=True, exist_ok=True)
    wanted = [wheels[0]] + [name for name in (CONSTRAINTS_NAME, EULA_NAME) if name in assets]
    for name in wanted:
        asset = assets[name]
        url = str(asset.get("browser_download_url") or "")
        if not url.startswith("https://"):
            raise InstallError(f"GitHub gave no download address for {name}.")
        say(f"Downloading {name} from release {tag_name}")
        try:
            data = _https_get(url)
        except (urllib.error.URLError, OSError) as exc:
            raise InstallError(NO_NETWORK.format(detail=str(getattr(exc, "reason", None) or exc))) from None
        expected = _asset_digest(asset)
        if expected and hashlib.sha256(data).hexdigest() != expected:
            raise InstallError(f"{name} does not match the checksum GitHub reports. It was not used. Try again.")
        (dest / name).write_bytes(data)
    wheel = dest / wheels[0]
    return wheel, _asset_digest(assets[wheels[0]])


# ------------------------------------------------------------------ the licence agreement


def read_record(root: Path) -> dict:
    try:
        data = json.loads((root / INSTALL_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_record(root: Path, **updates) -> None:
    record = read_record(root)
    record.update(updates)
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / (INSTALL_RECORD + ".tmp")
    tmp.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, root / INSTALL_RECORD)


def accept_eula(root: Path, accepted_flag: bool, folders: Sequence[Path], ask=None,
                interactive: bool | None = None) -> bool:
    """Ask once per EULA version; True when it was accepted now (the caller records it after the install).

    --accept-eula answers for scripts. Nothing is created here, and nothing is installed without a yes.
    """
    if read_record(root).get("eula_version") == EULA_VERSION:
        return False
    local = next((folder / EULA_NAME for folder in folders if (folder / EULA_NAME).is_file()), None)
    where = str(local) if local else EULA_URL
    if not accepted_flag:
        if interactive is None:
            interactive = sys.stdin is not None and sys.stdin.isatty()
        say("Licence agreement")
        note(f"TaskWeave is licensed, not sold. Read the End User License Agreement before you install:\n  {where}")
        if not interactive:
            raise InstallError(
                "The licence agreement needs an answer, and this window cannot ask for one. Read it, then run the "
                "installer again with --accept-eula (on Windows: -AcceptEula)."
            )
        try:
            answer = (ask or input)("Type yes to accept the agreement and install TaskWeave: ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("yes", "y"):
            raise InstallError("The licence agreement was not accepted, so nothing was installed.")
    note("Licence agreement accepted.")
    return True


def record_eula(root: Path) -> None:
    write_record(root, eula_version=EULA_VERSION,
                 eula_accepted_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))


def claude_notes(which=shutil.which, windows: bool | None = None) -> list[str]:
    """Advice about the Claude Code CLI. Never fatal: the install itself does not need it.

    Sign-in is checked afterwards by `taskweave doctor`, which can ask the CLI.
    """
    found = which("claude")
    check = (
        "To check it after installing, run `claude --version`, then\n"
        '  claude -p "Reply with exactly BRIDGE_JOB_OK. Do not use tools."\n'
        "which should print BRIDGE_JOB_OK."
    )
    if not found:
        return ["Claude Code was not found on PATH. TaskWeave uses your own Claude Code, so install it from "
                "https://www.anthropic.com/claude-code and sign in by running `claude` once. " + check]
    if (os.name == "nt" if windows is None else windows) and found.lower().endswith(SHIM_SUFFIXES):
        # TaskWeave runs the claude.exe that npm's claude.cmd starts (never the .cmd); doctor checks it is there.
        return [f"`claude` on PATH is npm's script shim ({found}). That is fine: TaskWeave runs the claude.exe it "
                "starts, never the shim itself. If doctor says that claude.exe is missing, reinstall with "
                "`npm install -g @anthropic-ai/claude-code` (without --ignore-scripts). " + check]
    return []


# ------------------------------------------------------------------ the install


def create_venv(venv: Path) -> Path:
    python = venv_python(venv)
    if python.is_file():
        note(f"Using the existing virtual environment in {venv}")
        return python
    if venv.exists() and any(venv.iterdir()):
        raise InstallError(f"{venv} exists but is not a complete virtual environment. Remove it and run again.")
    say(f"Creating the virtual environment in {venv}")
    code = _stream([sys.executable, "-m", "venv", str(venv)])
    if code != 0 or not python.is_file():
        raise InstallError(f"Creating the virtual environment failed (exit code {code}).")
    return python


def install_wheel(python: Path, wheel: Path, extra_pip_args: Sequence[str] = (),
                  constraints: Path | None = None, wheelhouse: Path | None = None) -> None:
    """Install the wheel. The same version again changes nothing; a newer version upgrades.

    With ``wheelhouse`` (the dependency wheels of an install bundle), it first installs with no
    network at all (``--no-index``). With ``constraints`` (the release's constraints.txt), the
    dependencies are the versions the release was tested with. If pip cannot install those (for
    example a Python newer than the pins have wheels for), it tries once more without them and says so.
    """
    say("Installing the TaskWeave wheel")
    if wheelhouse is not None:
        offline = [str(python), "-m", "pip", "install", "--no-index", "--find-links", str(wheelhouse),
                   *extra_pip_args, *(["-c", str(constraints)] if constraints else []), str(wheel)]
        note(f"Installing from the dependencies bundled in {wheelhouse.name} (no download).")
        if _stream(offline) == 0:
            return
        note("The bundled dependencies do not fit this Python; downloading them from PyPI instead.")
    if _stream([str(python), "-m", "pip", "install", "--upgrade", "pip", *extra_pip_args]) != 0:
        note("Could not upgrade pip; continuing with the installed version.")
    if constraints is not None:
        note(f"Using the tested dependency versions from {constraints.name}.")
        code = _stream([str(python), "-m", "pip", "install", *extra_pip_args, "-c", str(constraints), str(wheel)])
        if code == 0:
            return
        note(f"Installing with the tested versions failed (exit code {code}). Trying again with the newest "
             "versions pip finds; TaskWeave was not tested with those.")
    code = _stream([str(python), "-m", "pip", "install", *extra_pip_args, str(wheel)])
    if code != 0:
        raise InstallError(f"pip install failed (exit code {code}).")


def find_wheelhouse(*folders: Path) -> Path | None:
    """A ``wheelhouse`` folder of .whl files next to the wheel or the installer (an install bundle)."""
    for folder in folders:
        candidate = folder / WHEELHOUSE_NAME
        if candidate.is_dir() and not candidate.is_symlink() and any(candidate.glob("*.whl")):
            return candidate
    return None


def find_constraints(*folders: Path) -> Path | None:
    """The release's constraints.txt next to the wheel or the installer, checked when it can be.

    A copy that SHA256SUMS.txt lists with a different checksum is refused; a copy it does not list
    (or no checksum file) is used with a note, like the wheel.
    """
    for folder in folders:
        candidate = folder / CONSTRAINTS_NAME
        if candidate.is_symlink() or not candidate.is_file():
            continue
        expected, source = checksum_from_sums(candidate)
        if expected and sha256_of(candidate).lower() != expected.lower():
            raise InstallError(f"{CONSTRAINTS_NAME} does not match {source}. Download it again. Nothing was installed.")
        if not expected:
            note(f"Note: {CONSTRAINTS_NAME} was not checked against a checksum.")
        return candidate
    return None


def settings_file(python: Path) -> Path:
    proc = _capture([str(python), "-c",
                     "from taskweave_mcp.settings import settings_path; print(settings_path())"])
    text = (proc.stdout or "").strip()
    if proc.returncode != 0 or not text:
        raise InstallError("Could not determine the settings file path from the installed package.")
    return Path(text.splitlines()[-1])


def write_profile(path: Path, profile: str, root: Path, workspace: Path) -> bool:
    """Write the starter profile. Returns False (and writes nothing) when the settings file exists."""
    if path.exists():
        say(f"Keeping the existing settings file: {path}")
        return False
    say(f"Writing a starter profile '{profile}' to {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    text = (
        "# TaskWeave starter profile written by the installer.\n"
        "# Edit these values, or use the control center (taskweave-control).\n"
        f"[profiles.{profile}]\n"
        f"root = {toml_string(str(root))}\n"
        f"workspace = {toml_string(str(workspace))}\n"
        "jobs_dir = 'jobs'\n"
        "claude_bin = ''\n"
        "# Spending limits for a new install (US dollars); change or empty them in Settings.\n"
        "max_cost_usd = 2.0\n"
        "daily_budget_usd = 10.0\n"
    )
    path.write_bytes(text.encode("utf-8"))  # UTF-8 without a BOM, LF endings
    return True


PROFILE_HEADER = re.compile(r"""^\s*\[profiles\.(?:"([^"]+)"|'([^']+)'|([A-Za-z0-9_-]+))\]""", re.MULTILINE)


def existing_profiles(path: Path) -> list[str]:
    """Names of the profiles in an existing settings file (a plain text scan; nothing is parsed or changed)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [next(g for g in match.groups() if g) for match in PROFILE_HEADER.finditer(text)]


def control_running(port: int = CONTROL_PORT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


# ------------------------------------------------------------------ commands on PATH (item 3.5)

COMMANDS = ("taskweave", "taskweave-control", "taskweave-viewer")
RC_MARK = "# Added by the TaskWeave installer; `taskweave uninstall` removes it."


def add_commands_to_path(root: Path, venv: Path, *, windows: bool | None = None, environ=None,
                         home: Path | None = None, registry=None) -> dict:
    """Make `taskweave`, `taskweave-control` and `taskweave-viewer` work in a new terminal.

    Windows: copy the three launchers into <root>/bin (each one names the venv's python, so a copy
    works from anywhere) and add that folder to the user PATH in the registry. macOS and Linux: link
    them into ~/.local/bin, and when that folder is not on PATH, add one marked line to the shell's
    start-up file. Returns what was done, for install.json and uninstall. Never touches another
    program's command of the same name.
    """
    windows = (os.name == "nt") if windows is None else windows
    environ = os.environ if environ is None else environ
    done: dict = {}
    if windows:
        bin_dir = root / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        for name in COMMANDS:
            source = venv / "Scripts" / f"{name}.exe"
            if source.is_file():
                shutil.copy2(source, bin_dir / source.name)
        done["bin_dir"] = str(bin_dir)
        if _windows_path_add(str(bin_dir), registry):
            done["path_entry"] = str(bin_dir)
            note(f"Added {bin_dir} to your PATH. Open a new window to use `taskweave`.")
        return done
    home = Path.home() if home is None else home
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    linked = []
    for name in COMMANDS:
        source, link = venv / "bin" / name, bin_dir / name
        if not source.is_file():
            continue
        if link.is_symlink() and Path(os.readlink(link)) == source:
            linked.append(str(link))
            continue
        if link.exists() or link.is_symlink():
            note(f"Note: {link} already exists and is not TaskWeave's; it was left alone. Run {source} instead.")
            continue
        link.symlink_to(source)
        linked.append(str(link))
    done["links"] = linked
    on_path = str(bin_dir) in environ.get("PATH", "").split(os.pathsep)
    if not on_path:
        rc = _shell_rc(home, environ.get("SHELL", ""))
        text = rc.read_text(encoding="utf-8") if rc.is_file() else ""
        if RC_MARK not in text:
            line = 'export PATH="$HOME/.local/bin:$PATH"'
            with rc.open("a", encoding="utf-8") as handle:
                handle.write(("" if not text or text.endswith("\n") else "\n") + f"{RC_MARK}\n{line}\n")
        done["rc_file"] = str(rc)
        note(f"Added ~/.local/bin to PATH in {rc}. Open a new terminal to use `taskweave`.")
    return done


def _shell_rc(home: Path, shell: str) -> Path:
    name = Path(shell).name
    if name == "zsh":
        return home / ".zshrc"
    if name == "bash":
        return home / (".bash_profile" if sys.platform == "darwin" else ".bashrc")
    return home / ".profile"


def _windows_path_add(folder: str, registry=None) -> bool:
    """Append ``folder`` to the user PATH (the registry key HKCU/Environment). True when it was added now."""
    try:
        reg = registry or __import__("winreg")
        with reg.OpenKey(reg.HKEY_CURRENT_USER, "Environment", 0, reg.KEY_READ | reg.KEY_WRITE) as key:
            try:
                current, kind = reg.QueryValueEx(key, "Path")
            except FileNotFoundError:
                current, kind = "", reg.REG_EXPAND_SZ
            entries = [e for e in str(current).split(";") if e]
            if any(e.rstrip("\\").lower() == folder.rstrip("\\").lower() for e in entries):
                return False
            reg.SetValueEx(key, "Path", 0, kind or reg.REG_EXPAND_SZ, ";".join([*entries, folder]))
    except OSError as exc:
        note(f"Note: could not add {folder} to PATH ({exc}). Run the commands from that folder instead.")
        return False
    _broadcast_environment_change()
    return True


def _windows_path_remove(folder: str, registry=None) -> None:
    try:
        reg = registry or __import__("winreg")
        with reg.OpenKey(reg.HKEY_CURRENT_USER, "Environment", 0, reg.KEY_READ | reg.KEY_WRITE) as key:
            current, kind = reg.QueryValueEx(key, "Path")
            entries = [e for e in str(current).split(";") if e]
            kept = [e for e in entries if e.rstrip("\\").lower() != folder.rstrip("\\").lower()]
            if kept != entries:
                reg.SetValueEx(key, "Path", 0, kind, ";".join(kept))
    except OSError:
        return
    _broadcast_environment_change()


def _broadcast_environment_change() -> None:
    """Tell running programs (Explorer) that PATH changed, so new windows see it."""
    if os.name != "nt":
        return
    try:
        import ctypes

        result = ctypes.c_ulong()
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 2000,
                                                 ctypes.byref(result))
    except (OSError, AttributeError):
        pass


# ------------------------------------------------------------------ shortcuts (item 3.6)

SHORTCUT_NAME = "TaskWeave Control Center"


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def windows_shortcut_script(folder: Path, control: Path, settings: Path) -> str:
    """PowerShell that writes the Start-menu shortcuts (open, stop) with WScript.Shell."""
    lines = ["$shell = New-Object -ComObject WScript.Shell",
             f"[void][System.IO.Directory]::CreateDirectory({_ps_quote(str(folder))})"]
    for name, arguments in ((SHORTCUT_NAME, "--background"), (f"Stop {SHORTCUT_NAME}", "--stop")):
        link = folder / f"{name}.lnk"
        link_arguments = arguments + ' --config "' + str(settings) + '"'
        lines += [
            f"$link = $shell.CreateShortcut({_ps_quote(str(link))})",
            f"$link.TargetPath = {_ps_quote(str(control))}",
            f"$link.Arguments = {_ps_quote(link_arguments)}",
            "$link.WindowStyle = 7",  # minimized: the console window only flashes
            f"$link.Description = {_ps_quote(name)}",
            "$link.Save()",
        ]
    return "\n".join(lines)


def create_shortcuts(control: Path, settings: Path, *, platform: str | None = None, home: Path | None = None,
                     environ=None, run=None) -> list[str]:
    """Shortcuts that open (or start) the control center and stop it. Returns the files written."""
    platform = sys.platform if platform is None else platform
    home = Path.home() if home is None else home
    environ = os.environ if environ is None else environ
    written: list[str] = []
    if platform.startswith("win"):
        appdata = environ.get("APPDATA") or str(home / "AppData" / "Roaming")
        folder = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "TaskWeave"
        script = windows_shortcut_script(folder, control, settings)
        result = (run or _capture)(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script])
        if result.returncode != 0:
            note("Note: the Start-menu shortcuts could not be created; use `taskweave-control --background`.")
            return []
        return [str(folder)]
    if platform == "darwin":
        folder = home / "Applications"
        folder.mkdir(parents=True, exist_ok=True)
        for name, arguments in ((SHORTCUT_NAME, "--background"), (f"Stop {SHORTCUT_NAME}", "--stop")):
            path = folder / f"{name}.command"
            path.write_text(f'#!/bin/sh\nexec "{control}" {arguments} --config "{settings}"\n', encoding="utf-8")
            path.chmod(0o755)
            written.append(str(path))
        return written
    folder = home / ".local" / "share" / "applications"
    folder.mkdir(parents=True, exist_ok=True)
    for name, arguments, slug in ((SHORTCUT_NAME, "--background", "taskweave-control"),
                                  (f"Stop {SHORTCUT_NAME}", "--stop", "taskweave-control-stop")):
        path = folder / f"{slug}.desktop"
        path.write_text(
            "[Desktop Entry]\nType=Application\n"
            f"Name={name}\nComment=TaskWeave: jobs, settings and health in your browser\n"
            f'Exec="{control}" {arguments} --config "{settings}"\nTerminal=false\nCategories=Development;\n',
            encoding="utf-8")
        written.append(str(path))
    return written


def open_control_center(control: Path, settings: Path, port: int = CONTROL_PORT) -> None:
    # A fresh install lands in the control center's first-run setup (folders, checks, test task).
    url = f"http://127.0.0.1:{port}/#setup"
    if control_running(port):
        note(f"A control center is already running at {url}")
        webbrowser.open(url)
        return
    say("Opening the control center")
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen([str(control), "--config", str(settings), "--port", str(port), "--setup"], **kwargs)
    except OSError as exc:
        raise InstallError(f"Could not start the control center: {exc}") from None
    note(f"It opens in your browser at {url.split('#')[0]}. It keeps running in the background; stop it with "
         "the 'Stop TaskWeave Control Center' shortcut or `taskweave-control --stop`.")


def local_wheel(folder: Path) -> Path | None:
    """The one TaskWeave wheel next to the installer, or None when there is none.

    A second wheel is an error: guessing which one the user wants is worse than asking. A
    browser-renamed download (``name (1).whl``) does not match WHEEL_NAME; it is named in a note
    so the user can delete it and download again.
    """
    try:
        entries = [p for p in folder.iterdir() if p.is_file()]
    except OSError as exc:
        raise InstallError(
            f"Could not read the folder next to the installer ({folder}): {exc.strerror or exc}"
        ) from None
    matches = sorted((p for p in entries if WHEEL_NAME.match(p.name)), key=lambda p: p.name.lower())
    if len(matches) > 1:
        names = "\n  ".join(p.name for p in matches)
        raise InstallError(
            "Several TaskWeave files are in this folder:\n  " + names + "\n"
            "Keep only the one you want and run this again, or pass the file with --wheel "
            "(on Windows: -Wheel)."
        )
    if matches:
        say(f"Using the wheel found in this folder: {matches[0].name}")
        return matches[0]
    others = sorted((p.name for p in entries if p.suffix.lower() == ".whl"), key=str.lower)
    if others:
        note(f"Note: found {', '.join(others)}, which is not a TaskWeave file name; if it is the wheel, "
             "delete it and download it again.")
    return None


def run_install(args: argparse.Namespace, report: InstallReport | None = None) -> int:
    report = report if report is not None else InstallReport()
    report.step("python")
    if sys.version_info < MIN_PYTHON:
        raise InstallError(
            f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer is required "
            f"(this is {sys.version_info.major}.{sys.version_info.minor}). Install it from "
            "https://www.python.org/downloads/ and run the installer again."
        )
    root = Path(args.root).expanduser() if args.root else default_root()
    workspace = Path(args.workspace).expanduser() if args.workspace else default_workspace()
    here = Path(__file__).resolve().parent
    folders = [Path(args.wheel).expanduser().resolve().parent] if args.wheel else []
    report.step("licence")
    newly_accepted = accept_eula(root, getattr(args, "accept_eula", False), [*folders, here])
    report.send = ask_send_report(root, getattr(args, "send_report", None))
    fetch = fetch_wheel if getattr(args, "gh", False) else fetch_release_https

    report.step("wheel")
    source = None
    origin = "download"
    if args.wheel:
        origin = "given"
        wheel = Path(args.wheel).expanduser().resolve()
        if not wheel.is_file():
            raise InstallError(f"Not a wheel file: {wheel}")
        expected = args.sha256
        if expected is None:
            expected, source = checksum_from_sums(wheel)
    elif args.tag:
        wheel, expected = fetch(args.repo, args.tag, root / "downloads")
    else:
        wheel = local_wheel(here)
        if wheel is None:
            wheel, expected = fetch(args.repo, None, root / "downloads")
        else:
            origin = "next_to_installer"
            expected = args.sha256
            if expected is None:
                expected, source = checksum_from_sums(wheel)
    verify_wheel(wheel, expected, mismatch=SUMS_MISMATCH if expected and source else None, source=source)
    report.fact("taskweave", wheel_version(wheel))
    report.fact("wheel_from", origin)

    report.step("folders")
    say("Creating folders")
    root.mkdir(parents=True, exist_ok=True)
    if newly_accepted:
        record_eula(root)
    if report_url() is not None:  # the answer, so an update does not ask again
        write_record(root, send_report=report.send)
    bootstrapped = {key: value for key, value in (
        ("uv", getattr(args, "bootstrapped_uv", None)),
        ("python_dir", getattr(args, "bootstrapped_python_dir", None)),
    ) if value}
    # What uninstall and update need: which Python built the venv, and whether TaskWeave installed it.
    write_record(root, base_python=sys.executable, venv=str(root / "venv"),
                 **({"bootstrap": bootstrapped} if bootstrapped else {}))
    report.fact("python_bootstrapped", bool(bootstrapped))
    workspace.mkdir(parents=True, exist_ok=True)
    starter = workspace / "README.txt"
    if not starter.exists():
        starter.write_bytes(
            WORKSPACE_NOTE.encode("utf-8")
        )

    for line in claude_notes():
        note(f"Note: {line}")

    constraints = find_constraints(wheel.parent, here)
    wheelhouse = find_wheelhouse(wheel.parent, here)
    venv = root / "venv"
    report.step("venv")
    python = create_venv(venv)
    report.step("install")
    report.fact("offline_wheels", wheelhouse is not None)
    report.fact("constraints", constraints is not None)
    install_wheel(python, wheel, args.pip_arg, constraints, wheelhouse)
    report.step("settings")
    settings = settings_file(python)
    created = write_profile(settings, args.profile, root, workspace)
    report.fact("settings", "created" if created else "kept")
    if created:
        (root / "jobs").mkdir(exist_ok=True)  # the starter profile's jobs_dir; doctor would warn that it is missing
    installer_copy = keep_installer_copy(root)
    write_record(root, settings=str(settings), installer=str(installer_copy) if installer_copy else None,
                 workspace=str(workspace), profile=args.profile,
                 **({"settings_created": True, "jobs_dir": str(root / "jobs")} if created else {}))
    if os.name == "nt" and installer_copy and not getattr(args, "no_shortcuts", False):  # listed like a shortcut
        write_record(root, uninstall_key=register_uninstall(root, installer_copy, installed_version(python)))
    taskweave = venv_command(venv, "taskweave")
    control = venv_command(venv, "taskweave-control")
    if not getattr(args, "no_path", False):
        report.step("path")
        say("Putting the taskweave commands on PATH")
        write_record(root, path=add_commands_to_path(root, venv))
    if not getattr(args, "no_shortcuts", False):
        report.step("shortcuts")
        shortcuts = create_shortcuts(control, settings)
        if shortcuts:
            note(f"Shortcuts: '{SHORTCUT_NAME}' opens the control center (starting it when needed); "
                 f"'Stop {SHORTCUT_NAME}' stops it.")
        write_record(root, shortcuts=shortcuts)
    profiles = [] if created else existing_profiles(settings)
    doctor = 0
    if created or args.profile in profiles:
        report.step("doctor")
        say("Running taskweave doctor")
        doctor = _stream([str(taskweave), "doctor", "--profile", args.profile, "--config", str(settings)])
        report.fact("doctor_exit", doctor)
        if doctor != 0:
            report.fact("doctor_checks", doctor_checks(taskweave, args.profile, settings))
            note(f"\ndoctor reported a problem (exit code {doctor}). The control center's Health section shows "
                 "what to fix. To check again:")
            note(f"  {taskweave} doctor --profile {args.profile} --config {settings}")
        else:
            note("\nTaskWeave is installed.")
        note(f"Settings file: {settings}")
        note("Start the MCP server (stdio):")
        note(f"  {taskweave} --profile {args.profile} --config {settings}")
    else:
        # An existing settings file is never edited, so a profile it lacks cannot be added here.
        have = f" (it has: {', '.join(profiles)})" if profiles else ""
        note(f"\nTaskWeave is installed. Your settings file {settings} has no profile '{args.profile}'{have}, "
             "and it was left unchanged, so doctor was not run.")
        note("Run the installer again with --profile <name> (-Profile on Windows) naming one of your profiles, "
             "or create a profile in the control center's Settings. Then check it with:")
        note(f"  {taskweave} doctor --profile <name> --config {settings}")
    if not args.no_open:
        report.step("open")
        open_control_center(control, settings)
    else:
        note("Open the control center:")
        note(f"  {control} --config {settings}")
    path = finish_report(root, report, "installed" if doctor == 0 else "doctor_failed")
    if doctor != 0 and path:
        note(f"An install report without paths or names is in {path}; attach it if you ask for help.")
    return doctor


# ------------------------------------------------------------------ install report (item 5.3)

REPORT_NAME = "install-report.json"  # in the install root, next to install.json
# Where reports go when the user says yes: an HTTPS endpoint the maintainer runs. Empty in this release, so
# the installer never asks and never sends; the report is only kept on this computer.
REPORT_URL = ""
REPORT_URL_ENV = "TASKWEAVE_INSTALL_REPORT_URL"  # overrides REPORT_URL, to try a collector before a release
REPORT_SCHEMA = 1
REPORT_QUESTION = (
    "May the installer send an anonymous install report to the TaskWeave maintainer? It holds your operating "
    "system, the Python and TaskWeave versions and which install steps worked; no paths, user names, file "
    "contents or prompts. You can read it first in {path}. [y/N] "
)
_SAFE_ID = re.compile(r"^[a-z0-9_.:-]{1,40}$")
_SAFE_VERSION = re.compile(r"^[0-9][0-9A-Za-z.+!-]{0,30}$")


class InstallReport:
    """What happened during one install: fixed step names and versions only, never a path or a name."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._started = clock()
        self.steps: list[dict] = []
        self.facts: dict = {}
        self.send = False  # set once the user has said yes (ask_send_report)

    def step(self, name: str) -> None:
        """Start a step; the step before it worked."""
        if self.steps and self.steps[-1]["ok"] is None:
            self.steps[-1]["ok"] = True
        self.steps.append({"step": name, "ok": None})

    def fact(self, key: str, value) -> None:
        self.facts[key] = value

    def as_dict(self, outcome: str) -> dict:
        steps = [dict(s) for s in self.steps]
        failed = None
        if steps and steps[-1]["ok"] is None:
            steps[-1]["ok"] = outcome != "failed"
            failed = steps[-1]["step"] if outcome == "failed" else None
        return {
            "schema": REPORT_SCHEMA, "outcome": outcome, "failed_step": failed, "steps": steps,
            "system": platform.system()[:20], "system_release": platform.release()[:40],
            "machine": platform.machine()[:20], "python": platform.python_version(),
            "eula_version": EULA_VERSION, "seconds": round(self._clock() - self._started), **self.facts,
        }


def report_url(environ=None) -> str | None:
    """The endpoint for opted-in reports, or None (none configured, or not HTTPS)."""
    url = ((environ if environ is not None else os.environ).get(REPORT_URL_ENV) or REPORT_URL).strip()
    return url if url.lower().startswith("https://") else None


def wheel_version(wheel: Path) -> str | None:
    parts = wheel.name.split("-")
    return parts[1] if len(parts) >= 2 and _SAFE_VERSION.match(parts[1]) else None


def ask_send_report(root: Path, choice: bool | None, ask=None, interactive: bool | None = None,
                    environ=None) -> bool:
    """Whether this install's report may be sent. Default no; asked only when an endpoint is configured.

    --send-report / --no-send-report answer for scripts; an earlier answer (install.json) is reused, so an
    update does not ask again.
    """
    if report_url(environ) is None:
        return False
    if choice is not None:
        return choice
    earlier = read_record(root).get("send_report")
    if isinstance(earlier, bool):
        return earlier
    if interactive is None:
        interactive = sys.stdin is not None and sys.stdin.isatty()
    if not interactive:
        return False
    try:
        answer = (ask or input)(REPORT_QUESTION.format(path=root / REPORT_NAME))
    except EOFError:
        answer = ""
    return answer.strip().lower() in ("y", "yes")


def doctor_checks(taskweave: Path, profile: str, settings: Path) -> list[dict]:
    """Each doctor check's id and status (never its text, which can hold paths), or [] when unreadable."""
    try:
        proc = _capture([str(taskweave), "doctor", "--profile", profile, "--config", str(settings), "--json"],
                        timeout=120)
        checks = json.loads(proc.stdout).get("checks")
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return []
    if not isinstance(checks, list):
        return []
    safe = (c for c in checks[:40] if isinstance(c, dict)
            and all(isinstance(c.get(k), str) and _SAFE_ID.match(c[k]) for k in ("id", "status")))
    return [{"id": c["id"], "status": c["status"]} for c in safe]


def post_report(url: str, data: dict, opener=None) -> bool:
    request = urllib.request.Request(
        url, data=json.dumps(data).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        with (opener or urllib.request.urlopen)(request, timeout=10) as response:
            return 200 <= getattr(response, "status", 200) < 300
    except (OSError, ValueError):
        return False


def finish_report(root: Path, report: InstallReport, outcome: str, opener=None, environ=None) -> Path | None:
    """Keep the report in the install folder (when it exists) and send it if the user said yes. Never raises."""
    data = report.as_dict(outcome)
    path = None
    if root.is_dir():
        try:
            (root / REPORT_NAME).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            path = root / REPORT_NAME
        except OSError:
            path = None
    url = report_url(environ)
    if report.send and url:
        if post_report(url, data, opener=opener):
            note("The anonymous install report was sent. Thank you.")
        else:
            note("The install report could not be sent; nothing else was affected.")
    return path


# ------------------------------------------------------------------ uninstall (item 3.7)

UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\TaskWeave"


def keep_installer_copy(root: Path) -> Path | None:
    """Keep this installer in the install folder, so uninstall and update can run it later."""
    target = root / "installer" / "taskweave_install.py"
    source = Path(__file__).resolve()
    if not source.is_file():
        note("Note: the installer could not keep a copy of itself; `taskweave uninstall` will not be available.")
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    if source != target.resolve():
        shutil.copy2(source, target)
    return target


def installed_version(python: Path) -> str:
    proc = _capture([str(python), "-c", "import taskweave_mcp; print(taskweave_mcp.__version__)"])
    return (proc.stdout or "").strip().splitlines()[-1] if proc.returncode == 0 and proc.stdout.strip() else ""


def delete_later_command(folder: Path, seconds: int = 3) -> str:
    """A cmd.exe command line that waits, then deletes `folder` (Windows only).

    One string, not a list: subprocess quotes list items for the C runtime, which would hand cmd.exe the
    path as \\"...\\", and rmdir rejects that ("The filename, directory name, or volume label syntax is
    incorrect"), so the folder was never removed."""
    return f'cmd.exe /d /c ping -n {seconds + 1} 127.0.0.1 >nul & rmdir /s /q "{folder}"'


def uninstall_command(root: Path, installer: Path, python: str | None = None) -> list[str]:
    return [python or sys.executable, str(installer), "--uninstall", "--root", str(root)]


def register_uninstall(root: Path, installer: Path, version: str, registry=None) -> str | None:
    """List TaskWeave under Windows Settings, Apps, with an Uninstall button that runs ours."""
    command = " ".join(f'"{part}"' for part in uninstall_command(root, installer))
    try:
        reg = registry or __import__("winreg")
        with reg.CreateKey(reg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
            for name, value in (("DisplayName", "TaskWeave"), ("DisplayVersion", version),
                                ("Publisher", "TaskWeave"), ("InstallLocation", str(root)),
                                ("UninstallString", command)):
                reg.SetValueEx(key, name, 0, reg.REG_SZ, value)
            for name in ("NoModify", "NoRepair"):
                reg.SetValueEx(key, name, 0, reg.REG_DWORD, 1)
    except OSError as exc:
        note(f"Note: TaskWeave could not be listed under Settings, Apps ({exc}); `taskweave uninstall` still works.")
        return None
    return UNINSTALL_KEY


def _remove(path: Path, attempts: int = 20) -> bool:
    """Delete a file or folder, retrying briefly while Windows still holds it (a program just exited)."""
    for attempt in range(attempts):
        try:
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if attempt == attempts - 1:
                return False
            import time

            time.sleep(0.5)
    return False


def _remove_rc_block(rc: Path) -> None:
    try:
        lines = rc.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError:
        return
    kept, skip_next = [], False
    for line in lines:
        if skip_next:
            skip_next = False
            if line.strip() == 'export PATH="$HOME/.local/bin:$PATH"':
                continue
        if line.strip() == RC_MARK:
            skip_next = True
            continue
        kept.append(line)
    rc.write_text("".join(kept), encoding="utf-8")


def run_uninstall(root: Path, *, remove_data: bool = False, assume_yes: bool = False, ask=None,
                  registry=None) -> int:
    """Remove what the installer added. Settings and jobs stay unless remove_data; the workspace always stays."""
    record = read_record(root)
    if not record:
        raise InstallError(f"No TaskWeave install was found in {root} (no {INSTALL_RECORD}).")
    what = "TaskWeave, its settings file and its jobs" if remove_data else "TaskWeave (your settings and jobs stay)"
    if not assume_yes:
        say(f"Uninstall {what} from {root}")
        answer = (ask or input)("Type yes to remove it: ")
        if answer.strip().lower() not in ("yes", "y"):
            note("Nothing was removed.")
            return 1
    venv = Path(record.get("venv") or root / "venv")
    settings = Path(record["settings"]) if record.get("settings") else None
    control = venv / ("Scripts/taskweave-control.exe" if os.name == "nt" else "bin/taskweave-control")
    if settings and control.is_file():
        say("Stopping the control center")
        _capture([str(control), "--stop", "--config", str(settings)], timeout=30)
    say("Removing shortcuts and PATH entries")
    for shortcut in record.get("shortcuts") or []:
        _remove(Path(shortcut))
    path_info = record.get("path") or {}
    if path_info.get("path_entry"):
        _windows_path_remove(path_info["path_entry"], registry)
    for link in path_info.get("links") or []:
        link_path = Path(link)
        if link_path.is_symlink() and str(Path(os.readlink(link_path))).startswith(str(venv)):
            _remove(link_path)
    if path_info.get("rc_file"):
        _remove_rc_block(Path(path_info["rc_file"]))
    if record.get("uninstall_key"):
        try:
            reg = registry or __import__("winreg")
            reg.DeleteKey(reg.HKEY_CURRENT_USER, record["uninstall_key"])
        except OSError:
            pass
    say("Removing the program")
    left = []
    for name in ("bin", "venv", "downloads", "uv", "uv-cache", "installer"):
        if not _remove(root / name):
            left.append(root / name)
    bootstrap = record.get("bootstrap") or {}
    python_dir = Path(bootstrap["python_dir"]) if bootstrap.get("python_dir") else None
    if python_dir is not None:
        if os.name == "nt" and Path(sys.executable).resolve().is_relative_to(python_dir.resolve()):
            # This uninstaller runs on that Python; Windows cannot delete it until it exits.
            subprocess.Popen(delete_later_command(python_dir),
                             creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif not _remove(python_dir):
            left.append(python_dir)
    if remove_data:
        say("Removing the settings file and jobs")
        if settings:
            for path in (settings, settings.with_name(settings.name + ".bak")):
                _remove(path)
        if record.get("jobs_dir"):
            _remove(Path(record["jobs_dir"]))
    _remove(root / REPORT_NAME)
    _remove(root / INSTALL_RECORD)
    try:
        root.rmdir()  # only when nothing else is left in it
    except OSError:
        pass
    if left:
        note("These could not be removed (close any TaskWeave window and delete them by hand):\n  "
             + "\n  ".join(str(p) for p in left))
        return 1
    note("\nTaskWeave was removed." + ("" if remove_data else f" Your settings ({settings}) and jobs were kept.")
         + " Your workspace folder is never removed. If you added TaskWeave to Claude Desktop, remove its entry "
         "there too (guide 09).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="install", description="Install TaskWeave into its own virtual environment and check it.",
    )
    p.add_argument("--wheel", help="path to taskweave_mcp-<version>-py3-none-any.whl (default: the one "
                                   "next to this file, or download the latest release with the GitHub CLI)")
    p.add_argument("--sha256", help="expected SHA-256 of --wheel (optional)")
    p.add_argument("--tag", help="release tag to download, for example v0.1.0 (default: the latest release)")
    p.add_argument("--root", help="folder for the virtual environment (default: per-user TaskWeave folder)")
    p.add_argument("--workspace", help="folder the coding agent may work in (default: ~/TaskWeaveWorkspace)")
    p.add_argument("--profile", default="taskweave", help="settings profile name (default: taskweave)")
    p.add_argument("--repo", default=REPO, help=argparse.SUPPRESS)
    p.add_argument("--gh", action="store_true",
                   help="download with the GitHub CLI instead of HTTPS (for a private repository; needs gh auth login)")
    p.add_argument("--accept-eula", action="store_true",
                   help="accept the End User License Agreement (EULA.md) without being asked")
    # Set by install.ps1 / install.sh when they installed a private Python with uv (recorded for uninstall).
    p.add_argument("--bootstrapped-uv", help=argparse.SUPPRESS)
    p.add_argument("--bootstrapped-python-dir", help=argparse.SUPPRESS)
    p.add_argument("--no-open", action="store_true", help="do not start and open the control center")
    p.add_argument("--no-shortcuts", action="store_true",
                   help="do not create the Start-menu / Applications shortcuts for the control center")
    p.add_argument("--no-path", action="store_true",
                   help="do not put the taskweave commands on PATH (Windows: user PATH; macOS, Linux: ~/.local/bin)")
    p.add_argument("--pip-arg", action="append", default=[], help=argparse.SUPPRESS)
    p.add_argument("--uninstall", action="store_true",
                   help="remove TaskWeave from --root (settings and jobs stay unless --remove-data)")
    p.add_argument("--remove-data", action="store_true", help="with --uninstall: also remove the settings and jobs")
    p.add_argument("--yes", action="store_true", help="with --uninstall: do not ask for confirmation")
    p.add_argument("--send-report", dest="send_report", action="store_true",
                   help="send the anonymous install report without asking (only when an endpoint is configured)")
    p.add_argument("--no-send-report", dest="send_report", action="store_false",
                   help="never send the install report, and do not ask")
    p.set_defaults(send_report=None)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = InstallReport()
    try:
        if args.uninstall:
            root = Path(args.root).expanduser() if args.root else default_root()
            return run_uninstall(root, remove_data=args.remove_data, assume_yes=args.yes)
        return run_install(args, report)
    except InstallError as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        if not args.uninstall:
            path = finish_report(Path(args.root).expanduser() if args.root else default_root(), report, "failed")
            if path:
                print(f"An install report without paths or names is in {path}; attach it if you ask for help.",
                      file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
