"""Process checks for the Connect page: prove a launcher, find the tunnel client, run its offline proxy.

The control center runs only a short list of things here, always as an argument list and never through a
shell: the generated launcher (through ``cmd.exe /d /c``, exactly as the tunnel client will), and the
tunnel client the user pointed at with ``--version`` or ``dev proxy``. Children get an environment without
keys, tokens or ``CONTROL_PLANE*`` variables. Every result is rebuilt field by field, redacted, scrubbed of
host paths and capped (docs/architecture/tunnel-step-plan.md, sections 4.2 and 6).
"""

from __future__ import annotations

import collections
import ipaddress
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from . import runner, tunnel_setup, verified_manifest
from .pathing import is_link_like
from .redaction import is_secret_name, redact, secret_values
from .tool_names import CHOICES, names_for

ALLOWED_SUFFIXES: tuple[str, ...] = ("", ".exe")
CLIENT_STEM = "tunnel-client"
MAX_TEXT = 400
MAX_BODY_BYTES = 64_000
MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "check", "version": "0"}},
}
HANDSHAKE_LINES = (
    json.dumps(INITIALIZE),
    json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
)


def child_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """This process's environment without anything that looks like a key, token or tunnel credential."""
    out: dict[str, str] = {}
    for name, value in (os.environ if base is None else base).items():
        up = name.upper()
        if is_secret_name(name) or up.startswith("CONTROL_PLANE") or up.startswith("OPENAI_"):
            continue
        out[name] = value
    return out


def _scrub(text: object, hide: Sequence[str] = ()) -> str:
    text = text if isinstance(text, str) else ""
    text = redact(text, secret_values())
    for value in sorted({h for h in [*hide, str(Path.home())] if h and len(h) > 3}, key=len, reverse=True):
        text = text.replace(value, "<path>")
    text = " ".join(text.split())
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def _fail(reason: str, *, version: object = None, hide: Sequence[str] = (), **extra: Any) -> dict[str, Any]:
    reason = _scrub(reason, hide)
    return {"ok": False, "reason": reason, "hint": tunnel_setup.hint_for(reason, version), **extra}


# ---------------------------------------------------------------- loopback requests

def check_loopback_url(url: object) -> urllib.parse.SplitResult:
    """The parsed URL, or raises ValueError unless it is plain http to this machine on a real port."""
    if not isinstance(url, str) or len(url) > 300:
        raise ValueError("not a URL")
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    try:
        port = parts.port
    except ValueError:
        raise ValueError("bad port") from None
    if parts.scheme != "http" or parts.username or parts.password:
        raise ValueError("only plain http to this machine is allowed")
    if host != "localhost":
        try:
            if not ipaddress.ip_address(host).is_loopback:
                raise ValueError("not a loopback address")
        except ValueError:
            raise ValueError("not a loopback address") from None
    if port is None or not 1024 <= port <= 65535:
        raise ValueError("the port must be between 1024 and 65535")
    return parts


def loopback_request(
    url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None, timeout: float = 10.0,
) -> tuple[int, str]:
    """GET or POST to a loopback URL: no proxy (HTTP_PROXY and system proxies are ignored), no redirects,
    body capped. Returns (status, body text). Connection errors raise OSError."""
    check_loopback_url(url)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):  # noqa: D102
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    request = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data else "GET")
    try:
        with opener.open(request, timeout=timeout) as response:  # noqa: S310 - checked above
            return response.status, response.read(MAX_BODY_BYTES).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(MAX_BODY_BYTES).decode("utf-8", "replace")
    except urllib.error.URLError as exc:
        raise OSError(str(exc.reason)) from None


def _server_info(body: str) -> dict[str, Any] | None:
    """``serverInfo`` from a JSON or event-stream reply to ``initialize``."""
    for chunk in body.splitlines():
        chunk = chunk.strip()
        if chunk.startswith("data:"):
            chunk = chunk[5:].strip()
        if not chunk.startswith("{"):
            continue
        try:
            info = json.loads(chunk).get("result", {}).get("serverInfo")
        except (json.JSONDecodeError, AttributeError):
            continue
        if isinstance(info, dict):
            return info
    return None


# ---------------------------------------------------------------- the launcher

def prove_launcher(
    argv: Sequence[str], *, log_path: Path | None = None, timeout: float = 60.0,
    expected_tools: Sequence[str] | None = None, hide: Sequence[str] = (),
) -> dict[str, Any]:
    """Start ``argv`` the way the tunnel client will and require exactly two MCP replies on stdout.

    Sends ``initialize``, ``initialized`` and ``tools/list`` and keeps stdin open until both replies have
    arrived (a server that sees end-of-input at once may exit before it answers the last request), waits a
    moment for any extra output, then closes stdin. A different number of stdout lines means something other
    than MCP messages reached stdout (or nothing started).

    With no ``expected_tools``, the reply is compared with each set of tool names TASKWEAVE_TOOL_NAMES can
    choose (tool_names.py) and the closest one is used, so a launcher whose profile picks ``task`` or
    ``research`` passes too.
    """
    try:
        proc = subprocess.Popen(
            list(argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=child_env(), text=True, encoding="utf-8", errors="replace",
        )
    except OSError as exc:
        return _fail(f"The launcher could not be started ({type(exc).__name__}).", hide=hide, lines=0)
    out_lines: list[str] = []
    err_lines: list[str] = []
    got_two = threading.Event()
    killed = False

    def pump(stream, sink, count_to_two=False):
        for line in stream:
            sink.append(line)
            if count_to_two and len([ln for ln in sink if ln.strip()]) >= 2:
                got_two.set()

    readers = [
        threading.Thread(target=pump, args=(proc.stdout, out_lines, True), daemon=True),
        threading.Thread(target=pump, args=(proc.stderr, err_lines), daemon=True),
    ]
    for reader in readers:
        reader.start()
    try:
        try:
            proc.stdin.write("\n".join(HANDSHAKE_LINES) + "\n")
            proc.stdin.flush()
        except OSError:
            pass  # it exited already; what it printed is judged below
        deadline = time.monotonic() + timeout
        while not got_two.is_set() and proc.poll() is None and time.monotonic() < deadline:
            got_two.wait(0.05)
        timed_out = not got_two.is_set() and proc.poll() is None
        if got_two.is_set():
            time.sleep(0.5)  # anything else the launcher prints shows up as an extra line
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=0.1 if timed_out else 10)
        except subprocess.TimeoutExpired:
            pass
    finally:
        if proc.poll() is None:
            killed = True  # it did not exit when its input ended; that is not a failed proof
            runner.terminate_tree_verified(proc.pid)
        for reader in readers:
            reader.join(timeout=2)
    if timed_out:
        return _fail("The launcher did not answer in time.", hide=hide, lines=0)
    out, err = "".join(out_lines), "".join(err_lines)
    lines = [ln for ln in out.splitlines() if ln.strip()]
    log_tail = ""
    if log_path is not None:
        try:
            log_tail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
        except OSError:
            pass
    detail = _scrub(err or log_tail, hide)
    if len(lines) != 2:
        what = ("It printed nothing." if not lines else
                f"It printed {len(lines)} lines instead of 2: something other than MCP replies reaches stdout "
                "(an echo in the launcher?).")
        if not lines:
            what += " Read taskweave-stderr.log next to the launcher."
        return _fail(f"{what} {detail}".strip(), hide=hide, lines=len(lines))
    try:
        first, second = (json.loads(ln) for ln in lines)
    except json.JSONDecodeError:
        return _fail("A line on stdout is not JSON, so the MCP client could not read it.", hide=hide, lines=2)
    info = (first.get("result") or {}).get("serverInfo") if isinstance(first, dict) else None
    tools = (second.get("result") or {}).get("tools") if isinstance(second, dict) else None
    names = sorted(t.get("name") for t in tools if isinstance(t, dict)) if isinstance(tools, list) else []
    if not isinstance(info, dict) or info.get("name") != "TaskWeave":
        return _fail("The launcher started something that is not TaskWeave.", hide=hide, lines=2)
    candidates = [expected_tools] if expected_tools is not None else [names_for(c) for c in CHOICES]
    missing, extra = min(((sorted(set(e) - set(names)), sorted(set(names) - set(e))) for e in candidates),
                         key=lambda pair: len(pair[0]) + len(pair[1]))
    exited_badly = not killed and proc.returncode not in (0, None)
    ok = not missing and not exited_badly
    result: dict[str, Any] = {
        "ok": ok, "lines": 2, "server_name": "TaskWeave",
        "server_version": _scrub(info.get("version"), hide)[:40], "tools": len(names),
        "tools_missing": missing, "tools_extra": extra, "reason": "", "hint": None,
    }
    if not ok:
        result["reason"] = "Some tools are missing from the reply." if missing else "TaskWeave exited with an error."
    return result


# ---------------------------------------------------------------- the tunnel client

def check_client_path(path: object) -> Path:
    """A regular file named ``tunnel-client`` (or ``tunnel-client.exe``), not a link. Raises ValueError."""
    if not isinstance(path, str) or not path.strip() or len(path) > 1000:
        raise ValueError("Enter the full path of tunnel-client.exe.")
    candidate = Path(path.strip().strip('"')).expanduser()
    if not candidate.is_absolute():
        raise ValueError("Use the full path, including the drive letter.")
    if candidate.stem.lower() != CLIENT_STEM or candidate.suffix.lower() not in ALLOWED_SUFFIXES:
        raise ValueError("The file must be named tunnel-client.exe (the one from the openai/tunnel-client release).")
    if is_link_like(candidate) or not candidate.is_file():
        raise ValueError("That file does not exist, or it is a link.")
    return candidate


def find_client(path: object = None) -> Path | None:
    """The tunnel client: the given path (validated), else the first ``tunnel-client`` on PATH."""
    if path:
        return check_client_path(path)
    found = shutil.which(CLIENT_STEM)
    if found:
        try:
            return check_client_path(found)
        except ValueError:
            return None
    return None


def client_version(exe: Path, *, timeout: float = 15.0) -> dict[str, Any]:
    """Run ``tunnel-client --version`` and say whether automation may use that version."""
    hide = [str(exe)]
    try:
        done = subprocess.run(
            [*runner.launcher(str(exe)), "--version"], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, env=child_env(), stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {**_fail(f"tunnel-client could not be started ({type(exc).__name__}).", hide=hide),
                **verified_manifest.assess(None)}
    text = (done.stdout or done.stderr or "").strip().splitlines()
    line = text[0] if text else ""
    assessment = verified_manifest.assess(line)
    return {"ok": done.returncode == 0 and assessment["version"] is not None, "reason": "", "hint": None,
            "version_line": _scrub(line, hide)[:80], **assessment}


def dev_proxy_proof(
    exe: Path, mcp_command: str, *, version: object = None, duration: int = 60, timeout: float = 45.0,
    post: Callable[..., tuple[int, str]] = loopback_request,
) -> dict[str, Any]:
    """Run ``tunnel-client dev proxy`` offline for ``mcp_command`` and send it an MCP ``initialize``.

    It needs no key, tunnel or network. The proxy's reported URL is data, not an instruction: it is used only
    if it is plain http to this machine. The proxy and its process tree are always stopped.
    """
    hide = [str(exe)]
    argv = [*runner.launcher(str(exe)), "dev", "proxy", "--mcp-command", mcp_command, "--print-json",
            "--duration", f"{int(duration)}s"]
    try:
        proc = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=child_env(), text=True, encoding="utf-8", errors="replace",
        )
    except OSError as exc:
        return _fail(f"The proxy could not be started ({type(exc).__name__}).", hide=hide, version=version)
    found: dict[str, Any] = {}
    lines: list[str] = []
    ready = threading.Event()

    def read_stdout() -> None:
        """Collect stdout until it holds a JSON object with ``mcp_url``. The object may be one line or
        pretty-printed over several (0.0.19 prints it indented), so each new line is tried against the text
        collected so far, from the first ``{``."""
        assert proc.stdout is not None
        buffer = ""
        for line in proc.stdout:
            lines.append(line)
            if found:
                continue
            buffer += line
            start = buffer.find("{")
            if start < 0 or "mcp_url" not in buffer:
                continue
            try:
                value = json.loads(buffer[start:])
            except json.JSONDecodeError:
                continue  # the object is not complete yet
            if isinstance(value, dict) and "mcp_url" in value:
                found.update(value)
                ready.set()

    err_tail: collections.deque[str] = collections.deque(maxlen=40)

    def read_stderr() -> None:
        """Drain stderr. The real client logs a great deal there (about 1.5 KB of start-up lines at once) and
        blocks when the pipe is full, so it must be read even though only its tail is ever shown."""
        assert proc.stderr is not None
        for line in proc.stderr:
            err_tail.append(line)

    threading.Thread(target=read_stdout, daemon=True).start()
    threading.Thread(target=read_stderr, daemon=True).start()
    try:
        if not ready.wait(min(timeout, 20.0)):
            # The tail of what the client logged says why (the start of its log is only start-up noise).
            tail = " | ".join(line.strip() for line in list(err_tail)[-3:])
            state = "It was still running." if proc.poll() is None else f"It exited with code {proc.returncode}."
            return _fail(f"The proxy did not report an address. {state} {tail or ''.join(lines)}",
                         hide=hide, version=version)
        url = found.get("mcp_url")
        try:
            check_loopback_url(url)
        except ValueError:
            return _fail("The proxy reported an address that is not on this machine, so it was not used.",
                         hide=hide, version=version)
        deadline = time.monotonic() + max(5.0, timeout - 20.0)
        status, body = 0, ""
        while time.monotonic() < deadline:
            try:
                status, body = post(url, data=json.dumps(INITIALIZE).encode(), headers=MCP_HEADERS, timeout=15.0)
                break
            except OSError:
                time.sleep(0.3)
        info = _server_info(body) if status == 200 else None
        if info and info.get("name") == "TaskWeave":
            return {"ok": True, "reason": "", "hint": None, "server_name": "TaskWeave",
                    "server_version": _scrub(info.get("version"), hide)[:40], "status": status}
        reason = (f"The proxy answered {status}. {body}" if status else "The proxy did not answer.")
        return _fail(reason, hide=hide, version=version, status=status)
    finally:
        runner.terminate_tree_verified(proc.pid)
        try:
            proc.communicate(timeout=5)
        except Exception:  # best effort; the tree was already stopped
            pass


# ---------------------------------------------------------------- the tunnel profile

PROFILE_TIMEOUT = 30.0


def port_is_free(port: int) -> bool:
    """Whether 127.0.0.1:port can be bound right now (the tunnel client's health listener needs it)."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _run_client(exe: Path, args: Sequence[str], *, timeout: float = PROFILE_TIMEOUT) -> tuple[int | None, str]:
    """Run one allow-listed tunnel-client command (argument list, no shell, key-free environment).
    Returns (exit code or None on timeout/failure to start, combined output capped)."""
    try:
        done = subprocess.run(
            [*runner.launcher(str(exe)), *args], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, env=child_env(), stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return None, "The tunnel client did not finish in time."
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"tunnel-client could not be started ({type(exc).__name__})."
    return done.returncode, ((done.stdout or "") + "\n" + (done.stderr or ""))[:MAX_BODY_BYTES]


def list_profiles(exe: Path, profile_dir: Path) -> list[str] | None:
    """Profile names in ``profile_dir`` (``profiles list --json``), or None when the answer is unusable."""
    code, text = _run_client(exe, ["profiles", "list", "--profile-dir", str(profile_dir), "--json"], timeout=15.0)
    if code != 0:
        return None
    try:
        rows = json.loads(text)
    except ValueError:
        return None
    if not isinstance(rows, list):
        return None
    return [r["name"] for r in rows if isinstance(r, dict) and isinstance(r.get("name"), str)]


def read_profile(profile_dir: Path, profile: str) -> dict[str, Any] | None:
    """The three scanned values of ``<profile_dir>/<profile>.yaml``, or None when it is absent or a link."""
    path = profile_dir / f"{profile}.yaml"
    if is_link_like(path) or not path.is_file():
        return None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            text = handle.read(tunnel_setup._SCAN_LIMIT)
    except OSError:
        return None
    return {**tunnel_setup.scan_profile(text), "path": str(path)}


def ensure_profile(
    exe: Path, *, profile: str, tunnel_id: str, mcp_command: str, profile_dir: Path, port: int, key_ref: str,
    version: object = None,
) -> dict[str, Any]:
    """Create the tunnel profile with ``tunnel-client init`` (never ``--force``), or report the one that is
    already there. The tunnel ID is configuration, not a secret, but it is kept out of every message."""
    hide = [str(exe), str(profile_dir), tunnel_id]
    try:
        profile_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _fail(f"The profile folder could not be created ({exc.strerror or type(exc).__name__}).", hide=hide)
    if is_link_like(profile_dir):
        return _fail("The profile folder is a link; choose another folder.", hide=hide)
    existing = read_profile(profile_dir, profile)
    created = False
    if existing is None:
        if not port_is_free(port):
            return _fail(f"Port {port} is already in use on this computer, usually by a tunnel client that is "
                         "already running. Choose another port.", hide=hide, version=version)
        args = tunnel_setup.init_args(profile=profile, tunnel_id=tunnel_id, mcp_command=mcp_command,
                                      profile_dir=str(profile_dir), port=port, key_ref=key_ref)
        code, text = _run_client(exe, args)
        if code != 0:
            return _fail(text or "tunnel-client init failed.", hide=hide, version=version)
        created = True
        existing = read_profile(profile_dir, profile)
        if existing is None:
            return _fail("tunnel-client reported success but no profile file was found.", hide=hide, version=version)
    try:
        tunnel_setup.split_key_reference(existing["api_key"])
    except tunnel_setup.LauncherError as exc:
        return _fail(str(exc), hide=hide, version=version)
    names = list_profiles(exe, profile_dir)
    return {
        "ok": True, "reason": "", "hint": None, "created": created, "profile": profile,
        "profile_path": existing["path"], "port": existing["port"], "tunnel_id": existing["tunnel_id"],
        "key_reference": existing["api_key"], "listed": bool(names is not None and profile in names),
    }


# ---------------------------------------------------------------- readiness and the first job

READY_STATES = ("ready", "not_ready", "down")
JOB_STATUSES = ("queued", "running", "completed", "failed", "timed_out", "cancelled")
MAX_JOB_ENTRIES = 5000


def readiness(
    port: int, *, request: Callable[..., tuple[int, str]] = loopback_request,
) -> dict[str, Any]:
    """Ask the tunnel client's health listener whether it is ready. Advisory only: ``/readyz`` was verified on
    0.0.17 and 0.0.18 and is not verified on newer versions (it needs a real key and tunnel), so anything
    other than a plain ``200 ready`` is reported as "not ready yet" and never as a verdict on the setup."""
    url = f"http://127.0.0.1:{int(port)}/readyz"
    try:
        status, body = request(url, timeout=3.0)
    except OSError:
        return {"state": "down", "status": None,
                "reason": "Nothing is listening on that port: the tunnel client is not running, or it uses "
                          "another port."}
    except ValueError as exc:
        return {"state": "down", "status": None, "reason": _scrub(str(exc))}
    if status == 200 and body.strip().lower() == "ready":
        return {"state": "ready", "status": 200, "reason": ""}
    shown = _scrub(body)
    if status == 200:
        return {"state": "not_ready", "status": 200, "reason": f"It answered 200 with an unexpected body. {shown}"}
    return {"state": "not_ready", "status": status, "reason": f"It answered {status}. {shown}".strip()}


def jobs_since(jobs_dir: Path, since: Any, *, limit: int = 5) -> dict[str, Any]:
    """Jobs in ``jobs_dir`` created after ``since`` (a datetime), newest first, from their metadata only.

    Read-only, and it never opens a prompt, a report or an artifact: each row is rebuilt from three known
    fields. The wizard's test job is not found, because it lives in its own subfolder, which does not look
    like a job folder."""
    from datetime import datetime, timezone

    from .viewer import JOB_ID_RE, _meta

    rows: list[tuple[datetime, dict[str, Any]]] = []
    seen = 0
    try:
        entries = os.scandir(jobs_dir)
    except OSError:
        return {"folder_ok": False, "jobs": [], "count": 0, "completed": False}
    with entries:
        for entry in entries:
            seen += 1
            if seen > MAX_JOB_ENTRIES:
                break
            if not JOB_ID_RE.fullmatch(entry.name) or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                continue
            meta, _ = _meta(Path(entry.path))
            created = meta.get("created_at")
            if not isinstance(created, str):
                continue
            try:
                moment = datetime.fromisoformat(created.replace("Z", "+00:00"))
            except ValueError:
                continue
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            if moment <= since:
                continue
            status = meta.get("status") if meta.get("status") in JOB_STATUSES else "unknown"
            mode = meta.get("permission_mode") or meta.get("mode")
            rows.append((moment, {
                "job_id": entry.name[:8], "status": status, "created_at": moment.isoformat(),
                "mode": mode if mode in ("read_only", "read_write", "full_repository") else None,
            }))
    rows.sort(key=lambda r: r[0], reverse=True)
    out = [row for _, row in rows]
    return {"folder_ok": True, "jobs": out[:limit], "count": len(out),
            "completed": any(r["status"] == "completed" for r in out)}
