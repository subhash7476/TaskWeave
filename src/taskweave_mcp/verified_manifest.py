"""Which tunnel-client versions the Connect page's automation was checked against.

tunnel-client is pre-1.0 and changes between releases, so everything TaskWeave leans on is listed here once,
as data (docs/architecture/tunnel-step-plan.md, section 4.5). The rules:

* below FLOOR the automated, launcher-dependent steps are refused (the manual README steps still work);
* a newer version that is not in VERIFIED_VERSIONS is allowed with a note naming the newest verified one;
* the detected version is shown next to every result.

``tests/test_tunnel_setup.py`` fails when this table, the stub tunnel client and the README's "verified"
paragraph disagree, so changing the floor or adding a version forces all three to be touched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

FLOOR: tuple[int, int, int] = (0, 0, 17)
# 0.0.19 was run offline on 2026-11-02 for every surface below that lists it. Not run on it: /readyz (it needs a
# real key and tunnel) and the stdio restart policy through `run` itself (only through `dev proxy`).
# tests/test_tunnel_setup.py pins exactly which surfaces are verified on 0.0.19.
VERIFIED_VERSIONS: tuple[str, ...] = ("0.0.17", "0.0.18", "0.0.19")


@dataclass(frozen=True)
class Surface:
    name: str
    relies_on: str
    verified_on: tuple[str, ...]


SURFACES: tuple[Surface, ...] = (
    Surface("--version", "one line starting with the version number (0.0.19: version, a plus sign, the git sha)",
            ("0.0.17", "0.0.18", "0.0.19")),
    Surface(
        "init --sample sample_mcp_stdio_local --profile P --tunnel-id T --mcp-command C (no --profile-dir)",
        "creates the profile in the %APPDATA% tunnel-client folder and refuses to overwrite it "
        "(the manual README path)",
        ("0.0.17", "0.0.18"),
    ),
    Surface(
        "init --profile-dir D --sample sample_mcp_stdio_local --profile P --tunnel-id T --mcp-command C "
        "--health-listen-addr A [--control-plane-api-key-ref R]",
        "creates D/P.yaml only; exits 1 with 'already exists; pass --force' when it is there. Without "
        "--profile-dir the 0.0.19 profile folder is ~/.config/tunnel-client and APPDATA/USERPROFILE overrides do "
        "not move it",
        ("0.0.19",),
    ),
    Surface("profiles list --profile-dir D --json", "a JSON array of {name, path}", ("0.0.19",)),
    Surface("profiles list", "lists profile names and file paths", ("0.0.17", "0.0.18")),
    Surface(
        "profile lines tunnel_id, api_key and listen_addr",
        "quoted values on their own lines: tunnel_id: \"...\", api_key: \"env:NAME\" (or file:PATH), "
        "listen_addr: \"127.0.0.1:PORT\"",
        ("0.0.19",),
    ),
    Surface(
        "doctor --profile P --profile-dir D --explain",
        "exit code 0 when every check passes and 2 when one fails; prints CHECK lines and RESULT",
        ("0.0.19",),
    ),
    Surface(
        "dev proxy --mcp-command C --print-json --duration 60s",
        "a JSON object with an mcp_url, on one line or indented over several (0.0.19 indents it); the client logs "
        "heavily to stderr, which must be drained; 502 or 'stdio MCP command failed' when the command cannot start",
        ("0.0.17", "0.0.18", "0.0.19"),
    ),
    Surface("listen_addr in the generated profile", "a quoted 127.0.0.1:<port> line", ("0.0.17", "0.0.18", "0.0.19")),
    Surface("/readyz", "200 and body 'ready' only when ready; /healthz is liveness only", ("0.0.17", "0.0.18")),
    Surface(
        "stdio child failure",
        "0.0.17 and 0.0.18: the client exits; 0.0.19: the child is restarted unless MCP_STDIO_FAILURE_POLICY=exit "
        "(seen with dev proxy; how fast `run` then ends was not measured)",
        ("0.0.17", "0.0.18", "0.0.19"),
    ),
    Surface(
        "tunnel ID format",
        "tunnel_ plus 32 lowercase letters or digits, with an optional 4-character namespace",
        ("0.0.17", "0.0.18"),
    ),
)

_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def parse_version(text: object) -> tuple[int, int, int] | None:
    """The version in the first line of ``--version`` output (``0.0.18+abc``, ``v0.0.18``), or None."""
    if not isinstance(text, str):
        return None
    match = _VERSION.search(text.strip().splitlines()[0] if text.strip() else "")
    return tuple(int(part) for part in match.groups()) if match else None  # type: ignore[return-value]


def newest_verified() -> str:
    return max(VERIFIED_VERSIONS, key=lambda v: parse_version(v) or (0, 0, 0))


def assess(version_text: object) -> dict[str, Any]:
    """Whether automation may use this tunnel-client, and what to tell the user about it."""
    parsed = parse_version(version_text)
    floor = ".".join(map(str, FLOOR))
    if parsed is None:
        return {
            "version": None, "supported": False, "verified": False,
            "note": "The version could not be read, so the automated steps are skipped. "
                    "Follow the manual steps in the README.",
        }
    shown = ".".join(map(str, parsed))
    if parsed < FLOOR:
        return {
            "version": shown, "supported": False, "verified": False,
            "note": f"tunnel-client {shown} is older than {floor}, which these steps need "
                    "(command splitting and namespaced tunnel IDs). Update it, or follow the manual README steps.",
        }
    if shown in VERIFIED_VERSIONS:
        return {"version": shown, "supported": True, "verified": True, "note": ""}
    return {
        "version": shown, "supported": True, "verified": False,
        "note": f"tunnel-client {shown} is newer than the versions these steps were checked on "
                f"(newest: {newest_verified()}). They should work; if one fails, use the manual README step.",
    }


def summary() -> dict[str, Any]:
    return {
        "floor": ".".join(map(str, FLOOR)), "verified": list(VERIFIED_VERSIONS),
        "surfaces": [
            {"name": s.name, "relies_on": s.relies_on, "verified_on": list(s.verified_on)} for s in SURFACES
        ],
    }
