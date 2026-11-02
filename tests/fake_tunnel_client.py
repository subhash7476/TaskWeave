"""Stub for the OpenAI tunnel client used by the automated tests. Never contacts OpenAI.

It models only the surfaces tunnel_checks relies on (see verified_manifest.py):

  --version                              prints FAKE_TC_VERSION (default: a version the manifest lists)
  dev proxy --mcp-command C --print-json --duration Ns
                                         serves an in-memory MCP endpoint on 127.0.0.1 and prints one JSON
                                         line with its mcp_url. A POST starts C the way the real client does,
                                         splitting it like a Unix shell (so a backslash path breaks, which is
                                         the trap the launcher generator exists to avoid), sends it the MCP
                                         handshake and relays its first reply; 502 when it cannot start.

  init --profile-dir D --profile P --tunnel-id T --mcp-command C [--health-listen-addr A]
       [--control-plane-api-key-ref R]
                                         writes D/P.yaml in the 0.0.19 layout; exit 1 when it exists (no --force).
                                         Exits 3 without --profile-dir: the real client then writes into the real
                                         home folder, which a test must never allow.
  profiles list --profile-dir D --json   a JSON array of {name, path}
  doctor --profile P --profile-dir D --explain
                                         exit 2 (RESULT fail) unless the profile's key variable is set or its key
                                         reference is a file:; prints CHECK lines
  run --profile P --profile-dir D        records its environment and exits 0

FAKE_TC_RECORD: a file path; init, doctor and run write a JSON record of their argv and of the environment they
received (which key-like variables were present, and MCP_STDIO_FAILURE_POLICY) there.
FAKE_TC_JSON: pretty (default, what 0.0.19 prints: an indented, multi-line object) | line (one line).
FAKE_TC_MODE: ok (default) | hostile_url (reports an address that is not on this machine) | no_url (prints no
JSON) | other_server (the reply names a different server).
"""

import json
import os
import shlex
import socketserver
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_VERSION = "0.0.18+fake"
INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "stub", "version": "0"}},
}


class QuietServer(ThreadingHTTPServer):
    """HTTPServer.server_bind asks the resolver for this machine's full name, which can take many seconds on
    a macOS runner; nothing here needs the name, so bind without it."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def start_child(command: str):
    argv = shlex.split(command)  # posix rules: a backslash is an escape character
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    proc.stdin.write(json.dumps(INITIALIZE) + "\n")
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    try:
        proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    return line.strip()


def make_handler(command: str, mode: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the test output quiet
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            try:
                reply = start_child(command)
            except (OSError, ValueError):
                reply = ""
            if not reply:
                body = b'{"error":"stdio MCP command failed"}'
                self.send_response(502)
            else:
                if mode == "other_server":
                    reply = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "Other"}}})
                body = reply.encode()
                self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def flag(argv, name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


def record(argv):
    path = os.environ.get("FAKE_TC_RECORD")
    if not path:
        return
    keys = [k for k in os.environ if any(w in k.upper() for w in ("KEY", "TOKEN", "CONTROL_PLANE", "OPENAI"))]
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": argv, "key_like_env": sorted(keys),
                                 "failure_policy": os.environ.get("MCP_STDIO_FAILURE_POLICY")}) + "\n")


PROFILE_TEMPLATE = """config_version: 1
control_plane:
  base_url: "https://api.openai.com"

  tunnel_id: "{tunnel_id}"
  api_key: "{api_key}"
health:
  # Keep a fixed port when you want a stable local admin URL.
  # listen_addr: "127.0.0.1:0" is also possible.
  listen_addr: "{listen}"
  # url_file: "/tmp/tunnel-client-health.url"
admin_ui:
  open_browser: false
log:
  level: info
  format: json
mcp:
  commands:
    - channel: main
      command: "{command}"
"""


def profile_main(argv):
    profile_dir = flag(argv, "--profile-dir")
    if profile_dir is None:
        print("stub: --profile-dir is required in tests", file=sys.stderr)
        return 3
    name = flag(argv, "--profile", "sample_mcp_with_dcr")
    path = os.path.join(profile_dir, name + ".yaml")
    if argv[0] == "init":
        record(argv)
        if os.path.exists(path) and "--force" not in argv:
            print(f'profile "{name}" already exists; pass --force to replace it', file=sys.stderr)
            return 1
        os.makedirs(profile_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(PROFILE_TEMPLATE.format(
                tunnel_id=flag(argv, "--tunnel-id", ""), api_key=flag(argv, "--control-plane-api-key-ref",
                                                                      "env:CONTROL_PLANE_API_KEY"),
                listen=flag(argv, "--health-listen-addr", "127.0.0.1:8080"), command=flag(argv, "--mcp-command", "")))
        print(f"Created profile {name} at {path}\nSample: sample_mcp_stdio_local")
        return 0
    if argv[:2] == ["profiles", "list"]:
        rows = [{"name": f[:-5], "path": os.path.join(profile_dir, f)}
                for f in sorted(os.listdir(profile_dir)) if f.endswith(".yaml")] if os.path.isdir(profile_dir) else []
        print(json.dumps(rows, indent=2))
        return 0
    record(argv)
    if argv[0] == "doctor":
        text = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        ref = next((row.split('"')[1] for row in text.splitlines() if row.strip().startswith("api_key:")), "")
        ok = (ref.startswith("file:") or (ref.startswith("env:") and os.environ.get(ref[4:]))) \
            and os.environ.get("FAKE_TC_DOCTOR") != "fail"
        print("CHECK profile_load             PASS " + path)
        print("CHECK control_plane_api_key    " + ("PASS" if ok else "FAIL"))
        print("\nRESULT " + ("pass" if ok else "fail"))
        return 0 if ok else 2
    if argv[0] == "run":
        print("stub run: started")
        return 0
    return 2


def main() -> int:
    argv = sys.argv[1:]
    if "--version" in argv:
        print(os.environ.get("FAKE_TC_VERSION", DEFAULT_VERSION))
        return 0
    if argv and (argv[0] in ("init", "doctor", "run") or argv[:2] == ["profiles", "list"]):
        return profile_main(argv)
    if argv[:2] == ["dev", "proxy"]:
        command = argv[argv.index("--mcp-command") + 1]
        duration = float(argv[argv.index("--duration") + 1].rstrip("s")) if "--duration" in argv else 60.0
        mode = os.environ.get("FAKE_TC_MODE", "ok")
        if os.environ.get("FAKE_TC_NOISE", "1") == "1":
            # The real client logs about a hundred start-up lines to stderr before it prints the address, and
            # blocks once an undrained pipe is full. Fill well past a 64 KB pipe buffer.
            sys.stderr.write("[Fx] PROVIDE\tsomething <= github.com/openai/tunnel-client/pkg/app\n" * 2500)
            sys.stderr.flush()
        server = QuietServer(("127.0.0.1", 0), make_handler(command, mode))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        indent = 2 if os.environ.get("FAKE_TC_JSON", "pretty") == "pretty" else None
        if mode == "hostile_url":
            print(json.dumps({"mcp_url": "http://10.1.2.3:8080/mcp"}, indent=indent), flush=True)
        elif mode != "no_url":
            print(json.dumps({"tunnel_id": "t", "mcp_url": f"http://127.0.0.1:{port}/mcp", "backend": "stub"},
                             indent=indent), flush=True)
        else:
            print("proxy starting", flush=True)
        time.sleep(duration)
        return 0
    print("unknown command", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
