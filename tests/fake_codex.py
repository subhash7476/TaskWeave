"""A stand-in for `codex` (the Codex CLI) in tests: --version, exec --help, login status, exec --json.

Environment:
  FAKE_CODEX_MODE   ok (default) | fail (a turn.failed event) | silent (no agent message)
  FAKE_CODEX_ARGS   if set, the argv is written here as JSON
  FAKE_CODEX_LOGIN  in (default) | out
"""

import json
import os
import sys


def main(argv: list[str]) -> int:
    if os.environ.get("FAKE_CODEX_ARGS"):
        with open(os.environ["FAKE_CODEX_ARGS"], "w", encoding="utf-8") as handle:
            json.dump({"argv": argv, "cwd": os.getcwd()}, handle)
    if argv[:1] == ["--version"]:
        print("codex-cli 0.166.0")
        return 0
    if argv[:2] == ["exec", "--help"]:
        print("Usage: codex exec [OPTIONS] [PROMPT]\n  --json\n  --sandbox <MODE>\n  --skip-git-repo-check\n"
              "  --ignore-user-config\n  --ignore-rules\n  --ephemeral\n  -C, --cd <DIR>\n  -m, --model <MODEL>")
        return 0
    if argv[:2] == ["login", "status"]:
        if os.environ.get("FAKE_CODEX_LOGIN", "in") == "out":
            print("Not logged in", file=sys.stderr)
            return 1
        print("Logged in using ChatGPT")
        return 0
    if argv[:1] != ["exec"]:
        return 2
    mode = os.environ.get("FAKE_CODEX_MODE", "ok")
    events = [{"type": "thread.started", "thread_id": "fake-thread"}, {"type": "turn.started"},
              {"type": "item.completed", "item": {"id": "c1", "type": "command_execution",
                                                  "command": "cat /home/someone/secret", "aggregated_output": "x"}}]
    if mode == "fail":
        events.append({"type": "turn.failed", "error": {"message": "model overloaded"}})
    elif mode == "ok":
        events.append({"type": "item.completed", "item": {"id": "m1", "type": "agent_message",
                                                          "text": "BRIDGE_JOB_OK"}})
        events.append({"type": "turn.completed", "usage": {"input_tokens": 1, "cached_input_tokens": 0,
                                                           "output_tokens": 1, "reasoning_output_tokens": 0}})
    for event in events:
        print(json.dumps(event), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
