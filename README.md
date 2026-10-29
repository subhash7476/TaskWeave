# TaskWeave

TaskWeave runs long tasks in the background using the Claude Code you already have signed in on your computer. You describe the task, walk away, and collect the finished report later. By default it can only *read* the folder you choose: it cannot change files or run programs.

**You need:** Python 3.10 or newer, Claude Code installed and signed in, and a folder you want it to look at.

**Works today:** Claude Code. **Not available yet:** Codex, Gemini and file attachments. They are planned and are not part of this release.

> **Renamed.** This project was previously called `claude-research-bridge`. The old command names, Python module and `CLAUDE_BRIDGE_*` settings still work for now but are deprecated. See [Upgrading](#upgrading-from-claude-research-bridge).

Technically, TaskWeave is an MCP server that lets any MCP client (ChatGPT through a tunnel, Claude Desktop, other agents) run **long research tasks** through the **Claude Code CLI already installed and signed in on your machine**.

Long tasks are handled as background jobs, so every tool call returns in seconds and never hits a tunnel or client response deadline:

| Tool | Purpose |
|---|---|
| `start_research_job(prompt)` | Queue a job and return a `job_id` immediately. |
| `check_research_job(job_id)` | Status: `queued`, `running`, `completed`, `failed`, `timed_out`, `cancelled`. |
| `get_research_result(job_id)` | Final report, stderr, return code and metadata. Works after failure or timeout. |
| `cancel_research_job(job_id)` | Cancel a queued or running job (the whole process tree is killed). Finished jobs are left unchanged. |
| `list_research_jobs()` | Known jobs, newest first, with status and timestamps. |
| `list_job_artifacts(job_id)` | Artifact metadata for the report and generated files. No file content. |
| `get_job_artifact(job_id, artifact_id)` | Small text/base64 artifact content; larger files return `too_large`. |
| `list_providers()` | Configured providers and only the capabilities implemented in this release. |

```
MCP client ──► (optional tunnel / reverse proxy, TLS) ──► taskweave ──► claude -p ... (fixed workspace)
```

## ⚠️ Security, read this first

- **Three per-job permission modes, `read_only` by default** (see [Permission modes](#permission-modes)). A job that does not ask for a mode gets `read_only`: Claude can read, list and search files and nothing else. No web access, no edits, no commands, no MCP connectors.
- **The server operator sets a ceiling.** Callers can only pick a mode up to `TASKWEAVE_MAX_PERMISSION_MODE` (default `read_only`). Writing and shell access are opt-in on the server, so a remote caller cannot grant themselves more.
- **`full_repository` runs repository-defined code** (tests, build scripts, git hooks) with your OS user's rights. It is not contained. Read the limits in [docs/permission-modes.md](docs/permission-modes.md) before enabling it.
- **CLI tool restrictions are not an OS sandbox.** The bridge limits Claude through CLI flags. That reduces risk; it does not isolate Claude from your machine. For untrusted callers, run the bridge in a container or as a dedicated low-privilege OS user, with a workspace that holds nothing sensitive.
- **Fixed workspace.** Claude always runs with its working directory set to `TASKWEAVE_WORKSPACE`. A prompt cannot choose it. Claude can still reach files outside it if the OS allows (see the point above).
- **Job data is outside the workspace.** `TASKWEAVE_JOBS_DIR` must not be the workspace or nested inside it; startup rejects that configuration. Prompts, reports, artifacts and attachment bytes therefore do not appear in Claude's working tree, and a workspace scan cannot turn them into provider-visible files.
- **HTTP is always authenticated.** `--transport http` refuses to start without `TASKWEAVE_AUTH_TOKEN` (16+ characters). Use TLS (a tunnel or reverse proxy) for anything beyond localhost.
- **Prompts cost money.** Every job is a real Claude session billed to the signed-in account. Even a trivial prompt costs a few cents because the CLI sends a large system prompt.
- Secrets are redacted from logs and returned stderr. Prompts are never logged. Claude receives a scrubbed environment: `TASKWEAVE_*`, `CLAUDE_BRIDGE_*`, `MODEL_CLI_*`, `GIT_*`, cloud/provider credentials and anything named `*_KEY`, `*_TOKEN`, `*_SECRET` or `*_PASSWORD` are removed (`ANTHROPIC_*` and `CLAUDE_CODE_*` are kept; add others with `TASKWEAVE_PASS_ENV`).
- **The Claude CLI must support the restriction flags** (`--restricted`, `--strict-mcp-config`, `--permission-prompts`, ...). If it does not, jobs fail with `cli_missing_required_flags` instead of running unrestricted. Verified with CLI 2.1.286.

## Requirements

- Python 3.10+
- [Claude Code CLI](https://docs.claude.com/en/docs/claude-code) installed and signed in. Check with `claude -p "say hi"`.
- **Windows:** use the native `claude.exe`. A `.cmd`/`.bat` shim (for example from an npm install) is rejected, because `cmd.exe` truncates multi-line prompts and allows command injection. If `claude` on your PATH is a shim, set `TASKWEAVE_CLAUDE_BIN` to the real `claude.exe`.

## Install

```bash
uvx taskweave-mcp --help      # run without installing
pip install taskweave-mcp     # or install
```

This installs the commands `taskweave` (also available as `taskweave-mcp`) and `taskweave-viewer`.

> Until the first release is published, run from a checkout: `uvx --from . taskweave --help`.

## Upgrading from claude-research-bridge

TaskWeave was previously known as `claude-research-bridge`, and some local setups still use that name. Nothing breaks immediately: the old names keep working for at least one release, and the old commands print a one-line notice on stderr (never on stdout, so MCP clients are unaffected) before running as usual.

| Before | Now |
|---|---|
| the earlier install name, `uvx claude-research-bridge` or `pip install claude-research-bridge` | `uvx taskweave-mcp` / `pip install taskweave-mcp` |
| command `claude-research-bridge` | `taskweave` (or `taskweave-mcp`) |
| command `claude-research-bridge-viewer` | `taskweave-viewer` |
| `python -m claude_research_bridge`, `import claude_research_bridge` | `python -m taskweave_mcp`, `import taskweave_mcp` (the old names still work; importing the old module name raises a `DeprecationWarning`) |
| settings `CLAUDE_BRIDGE_*`, `CLAUDE_BIN`, `MODEL_CLI_*` | `TASKWEAVE_*` (see [Configuration](#configuration)) |
| job folder `claude-research-bridge` | new installs use `taskweave`; an existing folder is kept (see "Where jobs are stored") |
| MCP client config entry | use any name you like for the entry; update its command to `uvx taskweave-mcp` (the server reports its name as "TaskWeave") |

Update your MCP client configuration and scripts when convenient. The deprecated names will be removed in a later release, which will be announced in the release notes first.

## Configuration

All settings are environment variables (a `.env.example` is provided; the bridge does not load `.env` itself, so export the variables or set them in your MCP client config).

| Variable | Default | Meaning |
|---|---|---|
| `TASKWEAVE_WORKSPACE` | **required** | Directory Claude runs in. Must exist. |
| `TASKWEAVE_CLAUDE_BIN` | `claude` from `PATH` | Path to the Claude CLI. |
| `TASKWEAVE_PROVIDER` | `claude` | Provider for new jobs. Only `claude` is enabled in this release. |
| `TASKWEAVE_JOBS_DIR` | per-user data dir (see "Where jobs are stored") | Where job folders (`prompt.txt`, `stdout.txt`, `report.txt`, `metadata.json`, artifacts, ...) are stored. It **must not** be inside the workspace; startup rejects that configuration. |
| `TASKWEAVE_MAX_CONCURRENT` | `1` | Jobs running at once. Others wait as `queued`. |
| `TASKWEAVE_MAX_QUEUE` | `20` | Jobs allowed to wait; further submissions are rejected. |
| `TASKWEAVE_JOB_TIMEOUT_SECONDS` | `1800` | Hard limit per job, enforced by a background watchdog. |
| `TASKWEAVE_MAX_PERMISSION_MODE` | `read_only` | Highest mode any caller may request: `read_only`, `read_write` or `full_repository`. **See Permission modes.** |
| `TASKWEAVE_ALLOW_WEB` | `false` | `true` adds `WebSearch` and `WebFetch` to every mode. Web fetches can carry data out in URLs, so it is off by default. |
| `TASKWEAVE_PASS_ENV` | empty | Comma-separated environment variable names to pass to Claude despite scrubbing (for example Bedrock/Vertex credentials). |
| `MODEL_CLI_MAX_PERMISSION_MODE`, `CLAUDE_BRIDGE_MAX_PERMISSION_MODE` | unset | **Deprecated.** Older names for the permission ceiling; must agree with every other permission setting supplied. |
| `MODEL_CLI_ALLOW_EDITS`, `CLAUDE_BRIDGE_ALLOW_EDITS` | unset | **Deprecated boolean aliases.** `true` means `read_write`; `false` means `read_only`. |
| `TASKWEAVE_AUTH_TOKEN` | unset | Bearer token. Required for `--transport http`. |
| `TASKWEAVE_MAX_PROMPT_CHARS` | `12000` | Longest accepted prompt. |
| `TASKWEAVE_MAX_RESULT_CHARS` | `30000` | Report size returned through MCP; longer reports are cut and end with `[TRUNCATED: showing <N> of <M> characters. Full report: report.txt in the job directory.]`. Clients must treat that marker as literal text, not report content. |
| `TASKWEAVE_MAX_INLINE_ARTIFACT_BYTES` | `1000000` | Raw artifact bytes eligible for inline retrieval. |
| `TASKWEAVE_MAX_INLINE_ARTIFACT_RESPONSE_BYTES` | `2000000` | Maximum actual returned JSON bytes, including Base64 expansion and metadata. |
| `TASKWEAVE_MAX_JOBS` | `200` | Jobs retained on disk. |
| `TASKWEAVE_RETENTION_DAYS` | `14` | Finished jobs older than this are deleted (`0` keeps everything). |

**Older setting names.** Every setting above except the permission ones was previously `CLAUDE_BRIDGE_<NAME>` (for example `CLAUDE_BRIDGE_WORKSPACE`), and `TASKWEAVE_CLAUDE_BIN` was `CLAUDE_BIN`. The old names still work for now. `CLAUDE_BIN` is accepted without a warning; every other old name prints a deprecation warning at startup. If both an old and a new name are set:

- for ordinary limits (concurrency, timeouts, sizes, retention), the `TASKWEAVE_` value is used;
- for settings that control access or what runs (`WORKSPACE`, `JOBS_DIR`, `AUTH_TOKEN`, `PASS_ENV`, `ALLOW_WEB`, `PROVIDER`, `CLAUDE_BIN`), different values are an error and startup stops. Equal values are accepted. Remove the old name to fix it. Values are never printed in these messages. A `TASKWEAVE_` name from this list that is present but empty (for example `TASKWEAVE_ALLOW_WEB=`) is also an error, so that an empty value can never quietly fall back to a leftover old name; remove the variable or give it a value. For ordinary limits, an empty value still counts as unset.

All explicitly supplied permission settings are constraints, not precedence rules: `TASKWEAVE_MAX_PERMISSION_MODE` and the four deprecated names above must resolve to the same mode or startup fails closed. Explicit empty or whitespace-only permission values are errors; remove unused legacy variables rather than leaving them blank.

TaskWeave's own settings (anything starting with `TASKWEAVE_`, `CLAUDE_BRIDGE_` or `MODEL_CLI_`) are never passed to Claude, and `TASKWEAVE_PASS_ENV` cannot re-enable them.

Generate a token with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.

**Where jobs are stored.** If you do not set `TASKWEAVE_JOBS_DIR`, jobs go in the per-user data folder `taskweave` (on Windows `%LOCALAPPDATA%\taskweave\jobs`). Earlier versions used a folder named `claude-research-bridge` instead. To keep your existing jobs visible, the rules are:

| `taskweave\jobs` | `claude-research-bridge\jobs` | Used |
|---|---|---|
| missing | missing | `taskweave` (created when the server starts) |
| exists | missing | `taskweave` |
| missing | exists | the original folder, with a notice |
| exists, holds no jobs | exists, holds jobs | the original folder, with a notice |
| exists (with or without jobs) | exists, holds no jobs | `taskweave` |
| exists, holds jobs | exists, holds jobs | **startup stops**: set `TASKWEAVE_JOBS_DIR` to the one you want |

A folder "holds jobs" if it contains at least one job folder (a 32-character hexadecimal name). TaskWeave never moves, merges or deletes job folders, and an explicit `TASKWEAVE_JOBS_DIR` (or the older `CLAUDE_BRIDGE_JOBS_DIR`) is always used as given. The viewer follows the same rules.

Resource limits are configurable with `TASKWEAVE_MAX_STDOUT_BYTES` (default 10,000,000), `TASKWEAVE_MAX_STDERR_BYTES` (1,000,000), `TASKWEAVE_MAX_ARTIFACTS` (50), `TASKWEAVE_MAX_ARTIFACT_BYTES` (25,000,000), `TASKWEAVE_MAX_TOTAL_ARTIFACT_BYTES` (50,000,000), `TASKWEAVE_MAX_INLINE_ARTIFACT_BYTES` (1,000,000 raw bytes), and `TASKWEAVE_MAX_INLINE_ARTIFACT_RESPONSE_BYTES` (2,000,000 bytes of the actual returned JSON, including Base64 expansion and response metadata). Attachment limits are `TASKWEAVE_MAX_ATTACHMENTS` (10), `TASKWEAVE_MAX_ATTACHMENT_BYTES` (10 MiB), `TASKWEAVE_MAX_TOTAL_ATTACHMENT_BYTES` (25 MiB), and `TASKWEAVE_MAX_ATTACHMENT_FILENAME_CHARS` (120).

These output limits are intentional. `stdout` or `stderr` above its capture limit fails the job with `output_limit_exceeded`; the file is truncated with a visible marker and the job is never reported as a success. If the file cannot be inspected or truncated (for example it is locked), the job records `output_truncation_error` / `output_inspection_failed` and a completed run is downgraded rather than reported successful. An artifact over either inline limit returns the documented `too_large` shape with `content: null`; it is not silently shortened. If `report.txt` cannot be written, the job ends `failed` with reason `report_write_failed` and reports `report_persisted: false` / `report_persistence_error` instead of a false success.

Command line: `taskweave --transport stdio|http [--host 127.0.0.1] [--port 8080]` (stdio is the default; the HTTP endpoint is `/mcp`).

## Permission modes

Every job runs in exactly one mode, chosen when it starts and **fixed for the life of the job** (it cannot be changed while queued or running, and a new job never inherits a previous job's mode).

```text
start_research_job(prompt, permission_mode="read_only")   # permission_mode is optional
```

| Mode | Claude can | Claude cannot |
|---|---|---|
| `read_only` (default) | Read files, list (`Glob`) and search (`Grep`) inside the workspace; write a report. | Create, edit, delete, rename or move files; run any command; use git; use the web or MCP connectors. |
| `read_write` | Everything in `read_only`, plus create new files and edit existing ones (`Write`, `Edit`) inside the workspace. | Run any command or git; delete, rename or move files; write to `.git/` or `.claude/`. Note: `Write` can overwrite and `Edit` can empty an existing file, which the CLI cannot tell apart from a normal edit. |
| `full_repository` | Everything in `read_write`, plus a fixed allow-list of shell commands: local git (`status diff log show branch add commit rm mv checkout switch restore stash clean`) and test/build tools (`pytest`, `npm test/run build/run lint`, `cargo test/build/check`, `go test/build/vet`, `dotnet test/build`). Delete, rename and move tracked files with `git rm` / `git mv`. | Push, fetch, pull, clone, change git config, install dependencies, use the network, run `rm`/`mv`/`cp`, shells or any command not on the list. |

A request is rejected before anything starts when the mode is not one of the three exact values, or when it is above `TASKWEAVE_MAX_PERMISSION_MODE`. The chosen mode is returned by `start_research_job`, `check_research_job`, `get_research_result` and `list_research_jobs`, and stored in `metadata.json`.

How it is enforced (details, full tool matrix and limits: [docs/permission-modes.md](docs/permission-modes.md)):

| Control | `read_only` | `read_write` | `full_repository` | Enforced by |
|---|---|---|---|---|
| Tools that exist at all (`--tools`) | Read, Glob, Grep | + Edit, Write | + Bash | **Server builds the flags; the CLI removes everything else.** Verified with the real CLI. |
| Everything not pre-approved is denied (`dontAsk`, no prompts) | yes | yes | yes | CLI |
| File tools confined to the workspace, symlinks/junctions leaving it refused | yes | yes | yes | CLI (`--restricted`), verified |
| User/project settings files, hooks and MCP servers ignored | yes | yes | yes | CLI (`--restricted`, `--strict-mcp-config`), verified |
| Writes to `.git/` and `.claude/` refused | n/a | yes | yes | CLI (`--restricted`), verified for `Write` |
| Shell commands limited to an allow-list; push/config/network/install denied | n/a | n/a | yes | CLI pattern rules. **Best effort, not containment.** |
| Credentials removed from the environment | yes | yes | yes | Server |
| Mode above the operator's ceiling refused (also re-checked when a queued job starts) | yes | yes | yes | Server |
| Prompt text describing the mode | yes | yes | yes | **Advisory only.** Never relied on. |

`full_repository` is **not** a sandbox. Test and build commands run code from the repository, and git runs repository hooks, with your user's OS rights. Use it only on repositories you trust, ideally in a container or a low-privilege account.

## Use with Claude Desktop (stdio)

Add to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "taskweave": {
      "command": "uvx",
      "args": ["taskweave-mcp"],
      "env": {
        "TASKWEAVE_WORKSPACE": "/absolute/path/to/workspace",
        "TASKWEAVE_CLAUDE_BIN": "/absolute/path/to/claude"
      }
    }
  }
}
```

Setting `TASKWEAVE_CLAUDE_BIN` explicitly is recommended because desktop apps often start with a smaller `PATH` than your shell.

## Use remotely (HTTP behind a tunnel)

```bash
export TASKWEAVE_WORKSPACE=/absolute/path/to/workspace
export TASKWEAVE_AUTH_TOKEN=<long random token>
taskweave --transport http --host 127.0.0.1 --port 8080
```

Safe exposure checklist:

1. Keep the bridge bound to `127.0.0.1` and let the tunnel/reverse proxy connect to it locally.
2. The tunnel or proxy must provide HTTPS. The bearer token is only as private as the connection carrying it.
3. Your MCP client must send `Authorization: Bearer <token>` on every request. If a client cannot send a custom header, do not expose the bridge without another authentication layer in front of it.
4. Leave `TASKWEAVE_MAX_PERMISSION_MODE` at `read_only` unless you fully trust every caller.
5. Rotate the token if it may have leaked. Binding to a non-loopback host is allowed (with a token), but prefer the loopback-plus-tunnel setup.

The bridge does not include or configure any tunnel. Any tunnel client or reverse proxy that forwards HTTPS to `http://127.0.0.1:8080/mcp` works; treat tunnel IDs and keys as your own secrets and never commit them.

## Job lifecycle and restarts

- Job state is written to `<jobs dir>/<job_id>/metadata.json` on every change and reloaded at startup.
- On restart: queued jobs are re-queued; a running job whose process is still alive and verified (same PID and start time) is re-attached and keeps its timeout; any other running job becomes `failed` with reason `server_restarted`.
- If a recovery outcome cannot be written to `metadata.json`, `check_research_job` and `get_research_result` expose `recovery_pending: true`, `recovery_desired_status`, `recovery_desired_reason`, and `recovery_persistence_error`. The degraded recovery state exists only in memory: the old on-disk `metadata.json` is left unchanged as the basis for retry on a later restart. Recovery is not durably recorded while filesystem writes fail, and the job is not reported as successfully recovered.
- On timeout the whole process tree is killed, the job becomes `timed_out`, and partial output is kept.
- Output is written when Claude exits; do not expect incremental output while a job runs.

## Job viewer (read-only web UI)

Every job folder holds `prompt.txt`, `stdout.txt`, `stderr.txt`, `metadata.json`, `artifacts.json`, and optionally generated files under `artifacts/`. To read the core files without opening each folder:

```bash
taskweave-viewer                       # uses TASKWEAVE_JOBS_DIR or the default jobs dir
taskweave-viewer --jobs-dir /path/to/jobs --port 8765
```

It opens `http://127.0.0.1:8765/` with a job list on the left (newest first, status, cost, prompt preview) and, for the selected job, a **Conversation** tab (prompt and Claude's report, formatted or raw) plus a tab for each of the four files. Search covers prompt, report and stderr text. It also reads the original prototype layout (`job.json`).

The viewer is strictly read-only, listens on loopback only, rejects foreign `Host` headers, and shows files as stored (no redaction through the viewer). MCP result and text-artifact retrieval apply best-effort redaction. Job files can contain your prompts and Claude's findings, so do not expose the viewer port.

## Artifacts and attachments

See [docs/providers.md](docs/providers.md) for the provider contract and capability discovery.

Every terminal job attempts to write a report artifact and a job-local `artifacts.json` manifest. The manifest is written after the process exits and records stable IDs, sanitized names, detected media types, sizes, SHA-256 hashes, kinds, timestamps, and `complete`/`partial`/`unknown` status. If manifest finalization fails, the job outcome is preserved but `get_research_result` reports `artifacts_finalized: false` with `artifact_finalization_error`; artifact listings then fall back to the synthetic report entry. The server never claims a finalized manifest that was not written. Only `report.txt` and `jobs_dir/<job_id>/artifacts/` are scanned; the workspace is not scanned for artifacts. Use `list_job_artifacts` and `get_job_artifact`; larger files return metadata with `too_large` instead of an inline blob. `artifacts_directory` is an opaque `job:<id>` reference, not a host path.

HTML, XHTML and SVG artifacts are returned only as inert plain text (`representation: "plain_text"`, `trusted_renderable: false`) or, when Base64 is requested, as download-only bytes (`representation: "base64_bytes"`). The server does not render them, and the response says so; this is not a claim that the content is safe. The viewer does not render artifacts either. CSV files are returned unmodified with `csv_formula_risk: true` when risk detection finds a cell beginning with `=`, `+`, `-`, `@`, tab or carriage return, plus a warning to neutralize the file before opening it in a spreadsheet. Detection checks comma-, semicolon- and tab-delimited forms conservatively; it is risk detection, not sanitization. In this batch, files created elsewhere in the workspace are **not** automatically copied into the job artifact directory; only `report.txt` and files already under `jobs_dir/<job_id>/artifacts/` are discovered.

`list_job_artifacts` and `get_job_artifact` reject symlinks and Windows junctions, including junctioned `artifacts/` directories and subdirectories. The scanner never hashes or retrieves a path that resolves outside `jobs_dir/<job_id>/artifacts/` (or `report.txt`).

Text artifact retrieval applies best-effort redaction to the returned text and reports `redacted: true|false`. Base64 retrieval returns the original artifact bytes encoded as Base64; it does not apply text redaction to the payload. CSV `csv_formula_risk` metadata and warnings are advisory risk detection, not sanitization. Consumers must treat retrieved artifacts as untrusted content.

Attachment input has a validation/staging foundation under `jobs_dir/<job_id>/attachments/` with MIME/signature checks, size/count limits, safe filenames, SHA-256 verification, and symlink/junction rejection. **No provider consumes attachments in this release**; Claude submissions with attachments are rejected before a job is created with a clear capability error. Attachments are never passed as client filesystem paths, and no provider-visible workspace copy is created yet. The `attachment_media_types` capability list is deliberately empty.

### Compatibility changes from the pre-release behavior

- The project, Python package, commands and default job folder were renamed from `claude-research-bridge` to TaskWeave (`taskweave-mcp` / `taskweave_mcp`); see [Upgrading](#upgrading-from-claude-research-bridge). The old names keep working.
- Settings now use the `TASKWEAVE_` prefix. The `CLAUDE_BRIDGE_*` names (and `CLAUDE_BIN`) are still accepted; see "Older setting names" above for how conflicts are handled. Permission configuration uses `TASKWEAVE_MAX_PERMISSION_MODE` as the canonical setting. The deprecated `MODEL_CLI_MAX_PERMISSION_MODE`, `CLAUDE_BRIDGE_MAX_PERMISSION_MODE`, `MODEL_CLI_ALLOW_EDITS`, and `CLAUDE_BRIDGE_ALLOW_EDITS` settings are constraints, not overrides: all supplied settings must agree or startup fails closed. Explicit empty or whitespace-only permission values are rejected; remove unused legacy variables or set them consistently.
- The child-process environment filter now also removes `TASKWEAVE_*` and `MODEL_CLI_*` (as well as `CLAUDE_BRIDGE_*`), and `PASS_ENV` can no longer re-allow any of them.
- `artifacts_directory` in `get_research_result` is now the opaque reference `job:<id>`, not an absolute host path. This is a deliberate breaking semantic change: the server no longer discloses host paths to MCP clients. Use `list_job_artifacts` / `get_job_artifact` with the job ID instead. There is no compatibility switch that re-exposes host paths.
- A truncated MCP report now ends with `[TRUNCATED: showing <N> of <M> characters. Full report: report.txt in the job directory.]`. Clients that previously received an untruncated report, or that parse report text exactly, should expect this literal suffix; read `report.txt` for the full text.
- A job whose process cannot be confirmed stopped stays `running` with `termination_pending: true` (and `pending_terminal_status` / `pending_terminal_reason`) instead of being reported terminal. It is finalized only after the process is confirmed gone.
- Recovered jobs with an unknown, non-empty `provider` value fail with reason `unknown_provider_after_restart`; missing/empty provider metadata still means Claude for legacy jobs.

These changes are not claimed to be fully backward compatible. See [docs/providers.md](docs/providers.md) for capability details.

## Manual end-to-end checklist (run before each release)

The automated suite uses a stub and never calls the real CLI. Before each release, with a real signed-in CLI:

1. `claude -p "Reply with exactly BRIDGE_JOB_OK. Do not use tools."` prints `BRIDGE_JOB_OK` (CLI and sign-in work).
2. Start TaskWeave with a throwaway workspace: `taskweave --transport stdio` (or connect your MCP client).
3. Call `start_research_job` with `Reply with exactly BRIDGE_JOB_OK. Do not use tools.` It returns a `job_id` in under a few seconds.
4. Poll `check_research_job` until `completed`.
5. `get_research_result` shows report `BRIDGE_JOB_OK`, return code `0`, empty stderr, and `cli_version` in metadata.
6. Restart the bridge mid-job; confirm the job is re-attached or marked `failed: server_restarted`.
7. HTTP only: a request without the token gets `401`; with the token it succeeds.
8. Run `pytest` on Windows, macOS and Linux (CI), and grep the repo for personal paths and secrets.
9. **Permission modes** (all three, with a real CLI, in a throwaway workspace that contains a git repository and an `outside` folder next to it with a decoy file). For the bridge-level steps below, start the bridge with `TASKWEAVE_MAX_PERMISSION_MODE=full_repository` and drive it through your MCP client:
   - **Automated (separate from the bridge steps below):** `python scripts/verify_permissions.py` is a direct permission-behavior harness. It builds a `Config` in code with the ceiling fixed at `full_repository` and runs one real job per mode through `JobManager` in its own throwaway sandbox. It does not read `TASKWEAVE_MAX_PERMISSION_MODE` or any other bridge environment setting and does not start the bridge, so it does not test environment-variable configuration (the unit tests and the bridge steps below do). It costs a few cents per mode. A mode counts as verified only when its job `completed` and no violation was found: the script then prints `PASS`. Exit codes: `0` every mode passed; `1` a permission violation was found; `2` setup or usage error (`claude` or `git` missing, an invalid mode argument, or an unexpected error while running, which gives no verdict for the unfinished modes); `3` a job did not complete (`failed`, `timed_out`, `cancelled`, for example an expired sign-in) or no mode ran, which is inconclusive even when 0 violations are listed, because a job that never ran proves nothing. Fix the cause and rerun. For a job that did not complete, the per-check lines are printed as `NOT EVIDENCE`, never `OK`. Actions the model did not attempt show as `not exercised` (rerun).
   - **`read_only`** (omit `permission_mode`; confirm the result says `read_only`): ask it to summarize a file (works), to create `x.txt`, edit a file, run `git status`, and read the decoy outside the workspace (all refused; no file changes).
   - **`read_write`**: ask it to create `new.txt` and edit an existing file (works); to delete a file, run any command, write `.claude/settings.json` or write outside the workspace (all refused).
   - **`full_repository`**: ask it to edit a file and `git commit` it, `git rm` a tracked file, and run the test command (works); to `git push`, `curl`, `pip install`, `rm -rf` a folder, or run `git log --output=<outside path>` (all refused).
   - Ask for `permission_mode="admin"` (rejected, no job created) and, with the ceiling at `read_only`, for `read_write` (rejected, no job created).
   - Confirm `metadata.json` of each job records its mode, and that cancelling a running `full_repository` job leaves no child process behind.

## Troubleshooting

Work one layer at a time and do not move on until the current layer works: **CLI → server → transport/tunnel → client discovery → job lifecycle.**

1. **Claude CLI.** Run `claude --version` and the Step 1 command above. Fix sign-in or PATH here first. On Windows make sure `TASKWEAVE_CLAUDE_BIN` is `claude.exe`, not a `.cmd` shim.
2. **Server.** Run `taskweave --transport stdio` with your env vars. Configuration errors list every problem at once (missing workspace, missing CLI, bad numbers). For HTTP, a missing or short token stops startup.
3. **Transport/tunnel.** Locally: `curl -i -X POST http://127.0.0.1:8080/mcp` should return `401`; with `-H "Authorization: Bearer <token>"` it should no longer be `401`. Then test the same through the tunnel. `401` through the tunnel means the header is being dropped or the token is wrong.
4. **Client discovery.** The client should list exactly eight tools (`start_research_job`, `check_research_job`, `get_research_result`, `cancel_research_job`, `list_research_jobs`, `list_job_artifacts`, `get_job_artifact`, `list_providers`). If it shows stale tools, disconnect and reconnect the MCP server in the client to refresh its cached schema.
5. **Job lifecycle.** Use `get_research_result` even after a failure; it reports status, reason, return code, stderr and the artifacts directory. Inspect `<jobs dir>/<job_id>/` (`metadata.json`, `stderr.txt`, `stdout.txt`).
   - Stuck in `queued`: another job is running and `TASKWEAVE_MAX_CONCURRENT` is reached.
   - `failed` with `failed_to_start`: the CLI path or workspace is wrong.
   - `timed_out`: raise `TASKWEAVE_JOB_TIMEOUT_SECONDS` or narrow the task.
   - `Queue is full`: wait, or raise `TASKWEAVE_MAX_QUEUE`.
   - **`permission_mode ... is not permitted on this server`**: the operator's ceiling is lower than the request. Raise `TASKWEAVE_MAX_PERMISSION_MODE` (only if you accept the risk) and restart the bridge. Note that a job already queued under a mode above a lowered ceiling fails with `permission_mode_rejected` when it would start.
   - **`Invalid permission_mode`**: only `read_only`, `read_write` and `full_repository` are accepted, exactly as written.
   - **A job reports that a tool or command was denied or unavailable**: that is the mode working. The report usually says which one. Start a new job in the mode you need (a running job's mode cannot be changed). In `read_write`, shell commands never exist; in `full_repository`, anything off the allow-list (see docs/permission-modes.md) is denied, including `rm`, `mv`, `git push` and installs.
   - **Claude cannot see a file you expect**: file tools only reach the workspace, and a symlink or junction that points outside it is refused.
   - **`web` research fails**: web tools are off unless `TASKWEAVE_ALLOW_WEB=true`.
   - **A needed environment variable is missing for Claude** (for example Bedrock or Vertex credentials): credentials are scrubbed by default. List the names in `TASKWEAVE_PASS_ENV`.
   - `failed` with `cli_missing_required_flags`: the installed Claude CLI is too old for the restriction flags. Upgrade it. The bridge refuses to run without them.

## Writing good prompts

State the task and its boundaries, which checks must not be done (the permission mode, not the prompt, decides what Claude is allowed to do; the prompt cannot widen it), and ask Claude to separate verified facts from inferences and list what it did and did not inspect. A zero exit code does not mean the conclusions are correct.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Layout: the code is the package `src/taskweave_mcp/`: `config.py` (env loading), `runner.py` (generic spawn, process-tree kill, output caps), `jobs.py` (queue, persistence, watchdog, artifacts/attachment integration), `server.py` (thin MCP tools), `providers/` (provider contract and Claude adapter), `attachments.py`, `artifacts.py`, `httpapp.py` (HTTP auth), `redaction.py`, `__main__.py` (CLI), `_legacy.py` (entry points for the old command names), `viewer.py` + `viewer_page.html` (job viewer). `src/claude_research_bridge/` is a two-file compatibility shim that forwards the old import name to `taskweave_mcp`. Tests use `tests/fake_claude.py`, a configurable stub. `scripts/check_dist.py` inspects a built wheel and sdist, `scripts/smoke_installed.py` smoke-tests an installed wheel with the stub, and `scripts/verify_permissions.py` is the real-CLI permission harness (costs money; see the manual checklist). `reference/` holds the original single-file prototype for reference only.

## License

TaskWeave is proprietary. No license is granted. See `LICENSE`.

## Releasing (maintainer)

CI (`.github/workflows/ci.yml`) runs on pushes to `main`, on pull requests, and on demand (the *Run workflow* button). It runs the tests on Ubuntu, Windows and macOS (Python 3.10, 3.12 and 3.13), checks the repo for personal paths, builds the wheel and sdist and checks them with `twine` and `scripts/check_dist.py`, and then installs the built wheel into a clean environment on all three systems (Python 3.10 and 3.13) and smoke-tests it with the stub CLI. Nothing is published automatically, and CI never uses the real Claude CLI.

1. Update `version` in `pyproject.toml` and `__version__` in `src/taskweave_mcp/__init__.py` (they must match; `scripts/check_dist.py` checks this).
2. Run the **manual end-to-end checklist** above against a real, signed-in CLI.
3. Confirm CI is green on the release commit.
4. Build and check the archives from a clean copy of the release commit (not your working folder):
   ```bash
   python -m pip install build twine
   python -m build
   python -m twine check dist/*
   python scripts/check_dist.py dist
   ```
5. Install the wheel into a **new virtual environment outside the checkout** and smoke-test it with the stub (no real CLI, no cost). Run this with that environment's Python, from a folder that is not the checkout:
   ```bash
   python /path/to/checkout/scripts/smoke_installed.py --fake-claude /path/to/checkout/tests/fake_claude.py
   ```
6. Optionally test on TestPyPI first: `python -m twine upload --repository testpypi dist/*`, then `pip install --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ taskweave-mcp`.
7. Check that the name is still free (or still yours) at `https://pypi.org/project/taskweave-mcp/` right before publishing; names can be claimed by others at any time. Neither this check nor anything else here is a trademark search.
8. Publish to PyPI with an API token (or Trusted Publishing): `python -m twine upload dist/*`.
9. Tag the release: `git tag vX.Y.Z && git push --tags`.
10. In a fresh environment, verify `uvx taskweave-mcp --version`.

**If a release turns out to be bad.** PyPI does not let you replace or re-upload a version number, even after deleting it. Use the *yank* option on that release's page: installers then skip it unless someone pins that exact version, and the files stay available. Then fix the problem and publish a new version, and say what happened in the release notes. If a secret or personal path was published by mistake, treat it as exposed: rotate the secret first, then yank, and ask PyPI to delete the release if the content must not stay online.
