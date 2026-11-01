"""Stub CLI for the test-only "echo" provider (tests/echo_provider.py). Never calls a real CLI.

It stands in for a second coding CLI so the provider-neutral paths (configuration, environment,
policy, health, viewer) can be tested without one installed. Behavior, from environment variables
(the ECHO_CLI_ prefix is the echo provider's own, so these reach it):

  ECHO_CLI_ARGS_FILE   if set, argv and the environment variable names are written here as JSON
  ECHO_CLI_RESULT      the text to return (default ECHO_JOB_OK)
  ECHO_CLI_FAIL        if set, report an error envelope
  ECHO_CLI_FAIL_EXIT   exit code for that envelope (default 2)
  ECHO_CLI_AUTH        "auth status": in (default) | out | missing
"""

import json
import os
import sys


def main() -> int:
    argv = sys.argv[1:]
    if "--version" in argv:
        print("1.2.3 (Echo CLI)")
        return 0
    if "--help" in argv:
        print("Usage: echo-cli --prompt <text> --mode <mode> [--effort <level>] [--model <name>]")
        return 0
    if argv[:2] == ["auth", "status"]:
        auth = os.environ.get("ECHO_CLI_AUTH", "in")
        if auth == "missing":
            return 1
        print(json.dumps({"signedIn": auth == "in", "via": "api-key", "account": "someone@example.com"}))
        return 0
    args_file = os.environ.get("ECHO_CLI_ARGS_FILE")
    if args_file:
        with open(args_file, "w", encoding="utf-8") as f:
            json.dump({"argv": argv, "cwd": os.getcwd(), "env_names": sorted(os.environ)}, f)
    if os.environ.get("ECHO_CLI_FAIL"):
        print(json.dumps({"ok": False, "error": "echo failed"}))
        return int(os.environ.get("ECHO_CLI_FAIL_EXIT", "2"))
    print(json.dumps({"ok": True, "text": os.environ.get("ECHO_CLI_RESULT", "ECHO_JOB_OK"),
                      "session": "echo-session", "model": "echo-1"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
