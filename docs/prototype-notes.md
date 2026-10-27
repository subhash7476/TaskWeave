# Prototype notes

Source: `reference/claude_research_job_server.py` (copied from the original machine-specific install; read-only reference).
Verified against Claude CLI `2.1.286` on the dev machine. Flags `--tools`, `--allowedTools`, `--disallowedTools`, `--permission-mode`, `--output-format`, `--model` all exist.

## What it does

Single-file FastMCP server (stdio) exposing three tools, backed by a background `subprocess.Popen` of the Claude CLI.

| Tool | Behavior |
|---|---|
| `start_research_job(prompt)` | Validates prompt (non-empty, <= 12000 chars), workspace and CLI exist, enforces `MAX_CONCURRENT_JOBS` (1) by **rejecting** if one is running. Creates `jobs/<uuid4hex>/`, writes `prompt.txt` (prompt wrapped in a boundary template), spawns Claude, returns `job_id` immediately. |
| `check_research_job(job_id)` | Validates ID format, refreshes status (poll process; enforce timeout), returns status, pid, timestamps, return code, stdout/stderr byte counts, error. |
| `get_research_result(job_id)` | Refreshes status; if running returns a "not finished" message. Otherwise reads stdout/stderr, parses the JSON result envelope (`result`, `modelUsage`, `session_id`), returns the last 30000 chars of report, last 8000 chars of stderr, return code, metadata. Works after failure. |

### Proven launch behavior (preserve)

```
[claude, "-p", <wrapped prompt>, "--output-format", "json",
 "--tools", "Read,Edit,Write,Glob,Grep,Bash", "--permission-mode", "auto"]
cwd=WORKSPACE, stdin=DEVNULL, stdout/stderr -> files in the job dir,
text=True, encoding="utf-8", errors="replace", shell=False
```

- Output goes to `stdout.txt` / `stderr.txt` files rather than pipes, so no pipe-buffer deadlock and output survives on disk.
- Output is JSON; the report is extracted from the `result` field, falling back to raw stdout if parsing fails.
- Job ID: `uuid4().hex`, validated as 32 hex chars before any filesystem access.
- Statuses used: `starting`, `running`, `completed`, `failed`, `failed_to_start`, `timed_out`.

## Disagreements with CLAUDE.md (resolved in favour of CLAUDE.md goals)

| Prototype | CLAUDE.md | Decision |
|---|---|---|
| Read/write + `Bash` + `--permission-mode auto` by default | Read-only by default; edits need `CLAUDE_BRIDGE_ALLOW_EDITS=true` | Follow CLAUDE.md (explicit refactor goal). Prototype behavior becomes the opt-in mode. |
| Metadata file `job.json` | `metadata.json` | Use `metadata.json`. |
| Concurrency over limit is rejected | Queue as `queued` up to a limit | Follow CLAUDE.md. |
| Statuses lack `queued`, `cancelled` | queued, running, completed, failed, timed_out, cancelled | Follow CLAUDE.md. |

## Bugs and fragile spots

1. **Hardcoded machine paths**: `WORKSPACE`, `BRIDGE_HOME`, fallback `CLAUDE_EXE`, and a path in the unknown-job error note.
2. **In-memory state** (`_job_meta`, `_processes`): after restart every old job returns "Unknown job ID", and running jobs are orphaned (the Claude process keeps running with no owner).
3. **No real watchdog**: timeout is only checked when someone polls. An unpolled job can run forever.
4. **`proc.kill()` kills only the parent.** Claude spawns children (Bash tool etc.); on Windows they survive. Needs process-tree termination (`taskkill /T /F` or Job Objects on Windows, process groups on POSIX).
5. **Concurrency check race / O(n)**: `running` list rebuilt by refreshing every job; no lock, so two near-simultaneous starts could both pass the check. No queue.
6. **Mixed "full path of CLI" check**: `os.path.isfile(CLAUDE_EXE)` is evaluated on every call; fine, but `shutil.which` fallback silently masks a missing CLI.
7. **Pipe-less but file handles opened in text mode** with `text=True` on `Popen` while also passing file objects: harmless, redundant.
8. **Prompt wrapper claims "Do not expose secrets"** but nothing enforces it; the CLI tool list is not an OS sandbox.
9. **`get_research_result` mutates metadata** (writes `models_used`, etc.) on read, and re-parses the whole stdout every call.
10. **Result truncation takes the tail** (`[-30000:]`) with only a boolean `truncated`; no marker text or pointer to the file.
11. **No retention/cleanup** of job dirs; no cap on queue or total jobs.
12. **Prompt is written to disk** (`prompt.txt`) and the full wrapped prompt is passed on the command line (visible in process listings, and subject to Windows command-line length limits ~32k). Consider passing long prompts via a file/stdin if the CLI supports it, or keep the 12000 cap.
13. **No auth, stdio only**; the tunnel handled exposure. HTTP transport needs bearer auth (new work).
14. **Error strings can leak paths** (workspace path in errors and responses).
15. No CLI version recorded in metadata.

## Reference-folder hygiene

The original prototype hard-coded machine-specific absolute paths (a fixed local workspace directory, a local install directory, and a per-user fallback location of the CLI executable). It contained no secrets (no keys or tunnel identifiers). Those paths were replaced by placeholders in `reference/claude_research_job_server.py` before publication, so the file documents the prototype's behaviour but is not runnable as-is. This is the very problem the refactor removes: every path is now configured through `CLAUDE_BRIDGE_*` environment variables.

## Setup guide cross-check (from the PDF)

- Prototype matches the PDF: MCP SDK pinned `mcp>=1.28,<2`; `--tools ""` fails and `--disallowedTools "*"` works for a no-tool probe; timeout checked only on refresh; one concurrent job; state in memory.
- The PDF's original design had the tunnel client launch the server over stdio. The standalone package must work with stdio or with HTTP behind any tunnel/reverse proxy; the tunnel client itself is out of scope.

## Verified against the installed CLI (2.1.286)

- `claude --help` now documents `--tools ""` as "disable all tools". The PDF recorded that it failed on an older version; the bridge does not rely on it.
- Read-only recipe accepted by the real CLI (exit 0, valid JSON envelope): `-p <prompt> --output-format json --tools Read,Glob,Grep,WebSearch,WebFetch --allowedTools <same> --permission-mode dontAsk`.
- A trivial prompt cost about US$0.15 (about 37k cache-creation input tokens of CLI system prompt), so even tiny jobs are not free.
- A Windows `.cmd`/`.bat` CLI shim goes through `cmd.exe`: multi-line prompts are truncated at the first newline and quotes enable command injection. Config rejects such shims; use the native `claude.exe`.
