"""Stub for the Claude CLI used by the automated tests. Never calls the real CLI.

Behavior is selected with environment variables:

  FAKE_CLAUDE_MODE        ok (default) | sleep | fail | large | grandchild | leak | read_dirs
  FAKE_CLAUDE_DELAY       seconds to wait before acting (default 0)
  FAKE_CLAUDE_SLEEP       seconds to sleep in sleep/grandchild modes (default 600)
  FAKE_CLAUDE_EXIT        exit code for fail mode (default 3)
  FAKE_CLAUDE_LARGE_BYTES size of the result text in large mode (default 200000)
  FAKE_CLAUDE_PIDFILE     grandchild mode: file receiving "<own pid> <grandchild pid>"
  FAKE_CLAUDE_HELP_OMIT   a flag name to leave out of --help (capability check tests)
  FAKE_CLAUDE_ARGS_FILE   if set, argv/cwd/env-leak info is written here as JSON
  FAKE_CLAUDE_RESULT      ok mode: the result text to return (default BRIDGE_JOB_OK)
  FAKE_CLAUDE_IS_ERROR    "1": return an error envelope (is_error true) with exit code 0
  FAKE_CLAUDE_AUTH        "auth status" output: in (default) | out | missing (no such command)
  FAKE_CLAUDE_STREAM_HOLD seconds to wait before the result event when --output-format stream-json is used
                          (default 0); the events before it are printed (and flushed) first
  FAKE_CLAUDE_EVENT_ARRAY "1": with --output-format json and --restricted, print every event and the
                          result as one JSON array, as Claude Code 2.1.317 does
  FAKE_CLAUDE_SUBTYPE     the result's subtype; with FAKE_CLAUDE_IS_ERROR=1 the result text is then
                          empty (e.g. error_max_budget_usd)
  FAKE_CLAUDE_COST        if set, the result's total_cost_usd (budget tests)
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

HOST_MARK = "HOSTMARK-C-Users-someone"  # stands for the workspace path, home folder and user name


def stream_events(text: str) -> list[dict]:
    return [
        {"type": "system", "subtype": "init", "cwd": HOST_MARK, "session_id": "fake-session-id",
         "scratchpad_path": HOST_MARK + "/scratch", "plugins": [HOST_MARK]},
        {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "THINKMARK reasoning"}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "I will read the file."},
            {"type": "tool_use", "name": "Read", "input": {"file_path": HOST_MARK + "/secret.txt"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "FILEMARK file contents"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Draft: " + text[:40]}]}},
        {"type": "rate_limit_event", "info": HOST_MARK},
    ]


def main() -> int:
    argv = sys.argv[1:]
    if "--version" in argv:
        print("9.9.9 (Fake Claude)")
        return 0
    if "--help" in argv:
        omit = os.environ.get("FAKE_CLAUDE_HELP_OMIT", "")
        flags = ["--restricted", "--strict-mcp-config", "--permission-prompts", "--permission-mode",
                 "--tools", "--allowedTools", "--disallowedTools", "--output-format"]
        print("Usage: claude [options]\n" + "\n".join(f"  {x} <v>" for x in flags if x != omit))
        return 0
    if argv[:2] == ["auth", "status"]:
        auth = os.environ.get("FAKE_CLAUDE_AUTH", "in")
        if auth == "missing":
            print("error: unknown command 'auth'", file=sys.stderr)
            return 1
        print(json.dumps({"loggedIn": auth == "in", "authMethod": "fake", "email": "someone@example.com"}))
        return 0

    args_file = os.environ.get("FAKE_CLAUDE_ARGS_FILE")
    if args_file:
        with open(args_file, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "argv": argv,
                    "cwd": os.getcwd(),
                    # Any TaskWeave setting (current or deprecated prefix) reaching the child is a leak.
                    "bridge_env": sorted(
                        k for k in os.environ
                        if k.upper().startswith(("TASKWEAVE_", "CLAUDE_BRIDGE_", "MODEL_CLI_"))
                    ),
                    "env_names": sorted(os.environ),
                },
                f,
            )

    time.sleep(float(os.environ.get("FAKE_CLAUDE_DELAY", "0")))
    mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
    long_sleep = float(os.environ.get("FAKE_CLAUDE_SLEEP", "600"))

    if mode == "sleep":
        print("partial output before timeout", flush=True)
        time.sleep(long_sleep)
        return 0

    if mode == "fail":
        print("something went wrong", file=sys.stderr, flush=True)
        return int(os.environ.get("FAKE_CLAUDE_EXIT", "3"))

    if mode == "leak":
        print("debug: ANTHROPIC_API_KEY=sk-ant-abcdefghijklmnopqrstuvwxyz0123 Authorization: Bearer abc123def456ghi789",
              file=sys.stderr, flush=True)
        return 1

    if mode == "grandchild":
        child = subprocess.Popen(
            [sys.executable, "-c", f"import time; time.sleep({long_sleep})"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        pidfile = os.environ.get("FAKE_CLAUDE_PIDFILE")
        if pidfile:
            with open(pidfile, "w", encoding="utf-8") as f:
                f.write(f"{os.getpid()} {child.pid}")
        print("spawned grandchild", flush=True)
        time.sleep(long_sleep)
        return 0

    if mode == "read_dirs":
        contents = []
        for value in argv:
            if not value.startswith("--add-dir="):
                continue
            folder = Path(value.split("=", 1)[1])
            if not folder.is_dir():
                continue
            for path in sorted(folder.iterdir()):
                if path.is_file():
                    try:
                        contents.append(path.read_text(encoding="utf-8"))
                    except UnicodeDecodeError:
                        contents.append("<binary>")
        text = "|".join(contents) or "NO_FILES"
    else:
        text = os.environ.get("FAKE_CLAUDE_RESULT", "BRIDGE_JOB_OK")
        if mode == "large":
            text = "x" * int(os.environ.get("FAKE_CLAUDE_LARGE_BYTES", "200000"))
    is_error = os.environ.get("FAKE_CLAUDE_IS_ERROR") == "1"
    streaming = "stream-json" in argv
    if streaming:
        # Shaped like the real stream: the init event carries host details, user events carry tool
        # results, assistant events carry text, tool calls (with inputs) and thinking.
        for event in stream_events(text):
            print(json.dumps(event), flush=True)
        time.sleep(float(os.environ.get("FAKE_CLAUDE_STREAM_HOLD", "0")))
    subtype = os.environ.get("FAKE_CLAUDE_SUBTYPE")
    result = {
        "type": "result",
        "subtype": subtype or "success",
        "is_error": is_error,
        "result": ("" if subtype else "fake provider error") if is_error else text,
        "session_id": "fake-session-id",
        "modelUsage": {"fake-model": {"inputTokens": 1, "outputTokens": 1}},
    }
    if os.environ.get("FAKE_CLAUDE_COST"):
        result["total_cost_usd"] = float(os.environ["FAKE_CLAUDE_COST"])
    if (not streaming and os.environ.get("FAKE_CLAUDE_EVENT_ARRAY") == "1"
            and "--restricted" in argv):
        print(json.dumps([*stream_events(text), result]))
    else:
        print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
