"""Stub for the OpenAI tunnel client used by the automated tests. Never contacts OpenAI.

It models only the surfaces tunnel_checks relies on (see verified_manifest.py):

  --version                              prints FAKE_TC_VERSION (default: a version the manifest lists)
  dev proxy --mcp-command C --print-json --duration Ns
                                         serves an in-memory MCP endpoint on 127.0.0.1 and prints one JSON
                                         line with its mcp_url. A POST starts C the way the real client does,
                                         splitting it like a Unix shell (so a backslash path breaks, which is
                                         the trap the launcher generator exists to avoid), sends it the MCP
                                         handshake and relays its first reply; 502 when it cannot start.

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


def main() -> int:
    argv = sys.argv[1:]
    if "--version" in argv:
        print(os.environ.get("FAKE_TC_VERSION", DEFAULT_VERSION))
        return 0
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
