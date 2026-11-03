# TaskWeave

TaskWeave runs long tasks in the background using the Claude Code you already have signed in on your computer. You describe the task, walk away, and collect the finished report later. By default it can only *read* the folder you choose: it cannot change files or run programs.

**You need:** Python 3.10 or newer, Claude Code installed and signed in, and a folder you want it to look at.

**New here?** The [user guides](docs/guides/README.md) take you from no install to a real task. Start with [Start here](docs/guides/00-start-here.md); it explains the Claude Desktop and ChatGPT paths. The rest of this README is the reference. User-visible changes are in [CHANGELOG.md](CHANGELOG.md).

**Works today:** Claude Code, with a choice of model and effort per job, follow-up turns grouped into threads, text files sent back as artifacts (CSV, Markdown, JSON, diagrams), read-only attachment input (text, Markdown, CSV, PDF and common images), and a local control center for jobs, settings and health checks. **Not available yet:** Codex, Gemini, attachments for jobs that can write, and binary files such as images back from Claude. They are planned and are not part of this release.

> **Renamed.** This project was previously called `claude-research-bridge`. The old command names, Python module and `CLAUDE_BRIDGE_*` settings still work for now but are deprecated. See [Upgrading](#upgrading-from-claude-research-bridge).

Technically, TaskWeave is an MCP server that lets any MCP client (ChatGPT through a tunnel, Claude Desktop, other agents) run **long research tasks** through the **Claude Code CLI already installed and signed in on your machine**.

Long tasks are handled as background jobs, so every tool call returns in seconds and never hits a tunnel or client response deadline:

| Tool | Purpose |
|---|---|
| `start_research_job(prompt)` | Queue a job and return a `job_id` and `thread_id` immediately. Optional: `permission_mode`, `model`, `effort`, `thread_id` to add a follow-up turn to the same thread, `carry_context` to prepend a capped tail of the previous turn's report, and `attachments` for read_only jobs. |
| `check_research_job(job_id)` | Status: `queued`, `running`, `completed`, `failed`, `timed_out`, `cancelled`. |
| `get_research_result(job_id)` | Final report, stderr, return code and metadata. Works after failure or timeout. |
| `cancel_research_job(job_id)` | Cancel a queued or running job (the whole process tree is killed). Finished jobs are left unchanged. |
| `list_research_jobs()` | Known jobs, newest first, with status, thread and timestamps. Pass `thread_id` to list one thread. |
| `list_job_artifacts(job_id)` | Artifact metadata for the report and the files Claude returned. No file content. |
| `get_job_artifact(job_id, artifact_id)` | Small text/base64 artifact content; larger files return `too_large`. |
| `list_providers()` | Configured providers, the capabilities implemented in this release, and the models and effort levels a job may choose (`job_choices`). |

Every tool error body keeps the human-readable `error` string and adds a stable
`error_code` that clients can branch on without matching English text:

| `error_code` | Meaning |
|---|---|
| `invalid_request` | The request is well-formed JSON but not acceptable. |
| `invalid_job_id`, `job_not_found` | The job ID is malformed, or no such job is retained. |
| `invalid_thread_id`, `thread_not_found`, `thread_expired`, `carry_context_unavailable` | The thread ID is malformed, was never seen, or its jobs were removed by retention; or carry_context needs a completed previous turn in that thread. |
| `invalid_prompt`, `prompt_too_long` | The prompt is empty or over `TASKWEAVE_MAX_PROMPT_CHARS`. |
| `invalid_provider_options` | `provider_options` is not an object. |
| `queue_full`, `too_many_jobs` | The waiting queue or the retained-job cap is full. |
| `permission_mode_rejected` | The requested mode is unknown, above the server's ceiling, or unsupported by the provider. |
| `model_not_allowed`, `invalid_model`, `invalid_effort`, `cost_cap_not_enforceable` | A per-job choice is outside the profile, malformed, or cannot be enforced by the provider. |
| `unknown_provider`, `unsupported_provider_option` | The provider is not configured here, or does not accept the option. |
| `unsupported_attachment` | An attachment is malformed, too large, of an unsupported type, or the job's permission mode cannot receive attachments. |
| `invalid_artifact_id`, `artifact_not_found`, `invalid_artifact_encoding`, `artifact_error` | An artifact lookup failed validation, was not found, or could not be read safely. |
| `filesystem_error` | A local file operation failed; details stay in the local log (never host paths). |
| `provider_error` | A provider adapter raised an error without a public code. |

Finished jobs also carry a provider-neutral `error_code` next to the historical
`reason` (for example `provider_reported_error` for either provider's error
envelope; other failures keep their existing reason). Successful jobs report
`error_code: null`.

```
MCP client ──► (optional tunnel / reverse proxy, TLS) ──► taskweave ──► claude -p ... (fixed workspace)
```

## ⚠️ Security, read this first

- **Three per-job permission modes, `read_only` by default** (see [Permission modes](#permission-modes)). A job that does not ask for a mode gets `read_only`: Claude can read, list and search files and nothing else. No web access, no edits, no commands, no MCP connectors.
- **The server operator sets a ceiling.** Callers can only pick a mode up to `TASKWEAVE_MAX_PERMISSION_MODE` (default `read_only`). Writing and shell access are opt-in on the server, so a remote caller cannot grant themselves more.
- **`full_repository` runs repository-defined code** (tests, build scripts, git hooks) with your OS user's rights. It is not contained. Read the limits in [docs/permission-modes.md](docs/permission-modes.md) before enabling it.
- **CLI tool restrictions are not an OS sandbox.** The bridge limits Claude through CLI flags. That reduces risk; it does not isolate Claude from your machine. For untrusted callers, run the bridge in a container or as a dedicated low-privilege OS user, with a workspace that holds nothing sensitive.
- **Fixed workspace.** Claude always runs with its working directory set to `TASKWEAVE_WORKSPACE`. A prompt cannot choose it. Claude can still reach files outside it if the OS allows (see the point above).
- **Data folders are read-only.** Folders in `TASKWEAVE_DATA_DIRS` are added only to `read_only` jobs, which have no tool that can write. `read_write` and `full_repository` jobs never get them. A data folder must not overlap the jobs folder. See [Read-only data folders](#read-only-data-folders).
- **Job data is outside the workspace.** `TASKWEAVE_JOBS_DIR` must not be the workspace or nested inside it; startup rejects that configuration. Prompts, reports, artifacts and attachment bytes therefore do not appear in Claude's working tree, and a workspace scan cannot turn them into provider-visible files.
- **The control center can change settings.** `taskweave-control` edits the settings file and runs the Claude CLI for health checks, so it listens on `127.0.0.1` only and needs a per-run token for every change and every check. Never expose it (or `taskweave-viewer`) through a tunnel.
- **HTTP is always authenticated.** `--transport http` refuses to start without `TASKWEAVE_AUTH_TOKEN` (16+ characters). Use TLS (a tunnel or reverse proxy) for anything beyond localhost.
- **Prompts cost money.** Every job is a real Claude session billed to the signed-in account. Even a trivial prompt can cost $0.20 or more on a large model, because the CLI sends and caches a large system prompt. Set a default model and `max_cost_usd` in the profile.
- Secrets are redacted from logs and returned stderr. Prompts are never logged. Claude receives a scrubbed environment: `TASKWEAVE_*`, `CLAUDE_BRIDGE_*`, `MODEL_CLI_*`, `GIT_*`, cloud/provider credentials and anything named `*_KEY`, `*_TOKEN`, `*_SECRET` or `*_PASSWORD` are removed (`ANTHROPIC_*` and `CLAUDE_CODE_*` are kept; add others with `TASKWEAVE_PASS_ENV`). Every other provider gets the same scrubbing, keeps only its own CLI's variables, and never sees another provider's (see [docs/providers.md](docs/providers.md)).
- **The Claude CLI must support the restriction flags** (`--restricted`, `--strict-mcp-config`, `--permission-prompts`, ...). If it does not, jobs fail with `cli_missing_required_flags` instead of running unrestricted. Verified with CLI 2.1.286.

## Requirements

- Python 3.10+
- [Claude Code CLI](https://docs.claude.com/en/docs/claude-code) installed and signed in. Check with `claude -p "say hi"`.
- **Windows:** use the native `claude.exe` from Claude Code's native installer (`irm https://claude.ai/install.ps1 | iex` in PowerShell; it lands in `%USERPROFILE%\.local\bin`). Installing with `npm install -g @anthropic-ai/claude-code` gives a `claude.cmd` shim instead, which is rejected because `cmd.exe` truncates multi-line prompts and allows command injection. `where.exe claude` shows which you have. If `claude` on your PATH is a shim, set `TASKWEAVE_CLAUDE_BIN` (or the profile's Claude CLI path) to the real `claude.exe`; once that works, `npm uninstall -g @anthropic-ai/claude-code` removes the npm copy.
- **Claude Code 2.1.317 and newer** print `--output-format json` as one JSON array of every session event when `--restricted` is passed, which TaskWeave always passes. TaskWeave reads only the final `result` element and never returns the other events (they hold host paths and tool output). TaskWeave 0.2.0rc1 and older do not read this shape: every job's report is the raw array, cut short, and the setup test fails with *The reply did not contain the expected text*.

## Install

**TaskWeave is distributed privately, as files attached to releases of its private GitHub repository. It is not on PyPI or any other public package index**, so `pip install taskweave-mcp` and `uvx taskweave-mcp` do not work. Install the wheel file (`taskweave_mcp-<version>-py3-none-any.whl`) into a virtual environment of its own.

**The browser way (Windows).** You need Python 3.10+ (the user guide "Before you install" lists the checks); you do not need the GitHub CLI.

1. Open the repository's **Releases** page and open the newest release. A release candidate is marked *Pre-release*; use one only when a guide tells you to.
2. Download these files into **one folder**:
   - `taskweave_mcp-<version>-py3-none-any.whl` (exactly one wheel);
   - `install.ps1` and `taskweave_install.py`;
   - `install.cmd`;
   - `SHA256SUMS.txt`.
3. Double-click `install.cmd`. If Windows says it protected your PC, choose **More info**, then **Run anyway**.

The installer finds the wheel in its own folder and checks it against `SHA256SUMS.txt`; no command is typed and no file name is needed. That check protects against a wrong, partial or corrupted download. It does not protect against a malicious release: whoever can replace the wheel can replace the checksum file next to it. If the browser renamed a repeated download to `... (1).whl`, delete it and download the wheel again: the installer ignores it and says so.

**The `gh` way (Windows, macOS, Linux).** You need Python 3.10+ and the [GitHub CLI](https://cli.github.com) signed in to an account that can see the repository (`gh auth login`). On Windows:

```powershell
gh release download --repo subhash7476/TaskWeave --pattern "install.ps1" --pattern "taskweave_install.py" --pattern "install.cmd" --pattern "*.whl" --pattern "SHA256SUMS.txt"
.\install.ps1
```

`SHA256SUMS.txt` must come too: without it the installer cannot check the wheel and says *no SHA-256 was available for this file, so it was not verified*. On macOS and Linux download `install.sh` instead of `install.ps1` and run `sh install.sh`. Without a tag, `gh release download` takes the latest full release; to install a release candidate, put its tag right after `download`, for example `gh release download v0.2.0rc3 --repo subhash7476/TaskWeave --pattern ...` (`gh` has no `--tag` option). The installer:

1. uses the one TaskWeave wheel next to it (checked against `SHA256SUMS.txt` when that file is present), or downloads the latest release's wheel with `gh` and checks its SHA-256 against the one GitHub reports (if GitHub reports none it says so and carries on);
2. creates a virtual environment (Windows: `%LOCALAPPDATA%\TaskWeave\venv`; macOS and Linux: `~/taskweave/venv`) and installs the wheel;
3. writes a starter `taskweave` profile and a workspace folder (`~/TaskWeaveWorkspace`), **never overwriting an existing settings file**;
4. runs `taskweave doctor` and tells you what to fix, for example a missing or unsigned Claude Code, or a `.cmd` shim that Windows must not use;
5. starts the control center and opens its **Setup** page in your browser (see [Control center](#control-center-and-settings-profiles); `-NoOpen` / `--no-open` skips this). It keeps running in the background with no window, so closing the browser tab does not stop it: on Windows end `taskweave-control.exe` in Task Manager (*Details* tab, *End process tree*); on macOS and Linux run `pkill -f taskweave-control`. A control center you start yourself in a terminal stops with Ctrl+C.

It does not start the MCP server or run a job, and it does not add the virtual environment's `Scripts` (Windows) or `bin` (macOS, Linux) folder to `PATH`, so a plain `taskweave` in a new window is not found. Type the commands by their full path, which the installer prints at the end (under *Start the MCP server (stdio)*); with the default folders:

```powershell
& "$env:LOCALAPPDATA\TaskWeave\venv\Scripts\taskweave.exe" --version
& "$env:LOCALAPPDATA\TaskWeave\venv\Scripts\taskweave.exe" doctor --profile taskweave --json
```

On macOS and Linux the same commands are `~/taskweave/venv/bin/taskweave --version` and `~/taskweave/venv/bin/taskweave doctor --profile taskweave --json`. Name the profile: without `--profile`, `doctor` checks only environment variables and reports the workspace as missing.

The settings file is the usual per-user one (or `TASKWEAVE_CONFIG`, if set); an existing file is never edited, so if it has no profile with the chosen name the installer says so, skips `doctor`, and tells you to pass `-Profile` with one of your profiles or to create one in the control center. Running it again is safe: the same version changes nothing, a newer release upgrades the package, and your settings are kept. Options: `-Wheel <file>` / `--wheel <file>` installs a wheel from another folder (no download happens), `-Tag v0.1.0` / `--tag v0.1.0` picks a release, and `-Root`, `-Workspace`, `-Profile` (`--root`, `--workspace`, `--profile`) change the folders and profile name. `install.cmd` accepts the same options and passes them to `install.ps1`. The installer needs `taskweave_install.py` next to it. From a checkout, run `.\scripts\install.ps1` or `sh scripts/install.sh` directly.

**macOS and Linux.** Download `install.sh`, `taskweave_install.py`, the wheel and `SHA256SUMS.txt` into one folder, open Terminal in that folder, and run one line:

```bash
sh install.sh
```

A browser download loses the executable bit, which is why the line starts with `sh`; a double-click installer is Windows-only.

Manual install, if you prefer to do each step yourself. Get the wheel from the repository's *Releases* page (you need access to the repository), or with the GitHub CLI after `gh auth login`:

```bash
gh release download vX.Y.Z --repo subhash7476/TaskWeave --pattern "*.whl"
```

Windows, step by step (PowerShell; the folder and version are examples, use the release you downloaded):

```powershell
py -3.12 -m venv C:\TaskWeave\venv
C:\TaskWeave\venv\Scripts\python.exe -m pip install C:\path\to\taskweave_mcp-X.Y.Z-py3-none-any.whl
C:\TaskWeave\venv\Scripts\taskweave.exe --version
C:\TaskWeave\venv\Scripts\taskweave.exe doctor
```

`taskweave doctor [--profile NAME] [--config FILE] [--json]` runs the same checks as the
control center's Health section: settings, each enabled CLI, the workspace, data folders and
the jobs folder. It prints `ok`, `warn` or `fail` for each, then `Overall`. Exit codes: `0`
ok or warnings only, `1` at least one failure, `2` the settings file or profile could not be
read. `--json` prints the full report for scripts.

macOS / Linux:

```bash
python3 -m venv ~/taskweave/venv
~/taskweave/venv/bin/python -m pip install /path/to/taskweave_mcp-X.Y.Z-py3-none-any.whl
~/taskweave/venv/bin/taskweave --version
```

`--version` prints `taskweave X.Y.Z`. This installs the commands `taskweave` (also available as `taskweave-mcp`), `taskweave-control` (the control center) and `taskweave-viewer` (the read-only session viewer).

To build the wheel from a checkout instead: `python -m pip install build`, then `python -m build` (the wheel lands in `dist/`). To run straight from a checkout without building: `uvx --from . taskweave --help`.

## Upgrading from claude-research-bridge

TaskWeave was previously known as `claude-research-bridge`, and some local setups still use that name. Nothing breaks immediately: the old names keep working for at least one release, and the old commands print a one-line notice on stderr (never on stdout, so MCP clients are unaffected) before running as usual.

| Before | Now |
|---|---|
| the earlier install name, `uvx claude-research-bridge` or `pip install claude-research-bridge` | the `taskweave-mcp` wheel (see [Install](#install)) |
| command `claude-research-bridge` | `taskweave` (or `taskweave-mcp`) |
| command `claude-research-bridge-viewer` | `taskweave-viewer` |
| `python -m claude_research_bridge`, `import claude_research_bridge` | `python -m taskweave_mcp`, `import taskweave_mcp` (the old names still work; importing the old module name raises a `DeprecationWarning`) |
| settings `CLAUDE_BRIDGE_*`, `CLAUDE_BIN`, `MODEL_CLI_*` | `TASKWEAVE_*` (see [Configuration](#configuration)) |
| job folder `claude-research-bridge` | new installs use `taskweave`; an existing folder is kept (see "Where jobs are stored") |
| MCP client config entry | use any name you like for the entry; point its command at the installed `taskweave` command (the server reports its name as "TaskWeave" and its own version) |

Update your MCP client configuration and scripts when convenient. The deprecated names will be removed in a later release, which will be announced in the release notes first.

## Configuration

Settings come from environment variables, or from a named profile in a settings file (see [Control center and settings profiles](#control-center-and-settings-profiles)); environment variables override profile values. A `.env.example` is provided; TaskWeave does not load `.env` itself, so export the variables or set them in your MCP client config.

| Variable | Default | Meaning |
|---|---|---|
| `TASKWEAVE_WORKSPACE` | **required** | Directory Claude runs in. Must exist. |
| `TASKWEAVE_CLAUDE_BIN` | `claude` from `PATH` | Path to the Claude CLI. |
| `TASKWEAVE_PROVIDERS` | `claude` | Providers this server runs, comma-separated. Only `claude` exists in this release; see [docs/providers.md](docs/providers.md) for how further providers are configured. |
| `TASKWEAVE_PROVIDER` | the first of `TASKWEAVE_PROVIDERS` | Provider for jobs whose client does not name one. Must be one of `TASKWEAVE_PROVIDERS`. |
| `TASKWEAVE_DATA_DIRS` | none | Extra folders that `read_only` jobs may read, as absolute paths separated like `PATH` (`;` on Windows, `:` elsewhere). Never added to `read_write` or `full_repository` jobs. See [Read-only data folders](#read-only-data-folders). |
| `TASKWEAVE_FOLDERS` | none | Named working folders a job can be run in, as `name\|mode\|path` entries separated like `PATH`. A job picks one by name; its mode is limited by the folder's mode and the permission cap. See [Working folders](#working-folders). |
| `TASKWEAVE_JOBS_DIR` | per-user data dir (see "Where jobs are stored") | Where job folders (`prompt.txt`, `stdout.txt`, `report.txt`, `metadata.json`, artifacts, ...) are stored. It **must not** be inside the workspace; startup rejects that configuration. |
| `TASKWEAVE_VIEWER_URL` | unset | Loopback address of the session viewer or control center, for example `http://127.0.0.1:8765`. When set, `start_research_job` adds a `watch_url` deep link to the returned turn. Only `http(s)` on `localhost`, `127.0.0.1` or `::1` is accepted, with no path, query, fragment or credentials. |
| `TASKWEAVE_MAX_CONCURRENT` | `1` | Jobs running at once. Others wait as `queued`. |
| `TASKWEAVE_MAX_QUEUE` | `20` | Jobs allowed to wait; further submissions are rejected. |
| `TASKWEAVE_JOB_TIMEOUT_SECONDS` | `1800` | Hard limit per job, enforced by a background watchdog. |
| `TASKWEAVE_MAX_PERMISSION_MODE` | `read_only` | Highest mode any caller may request: `read_only`, `read_write` or `full_repository`. **See Permission modes.** |
| `TASKWEAVE_ALLOW_WEB` | `false` | `true` adds `WebSearch` and `WebFetch` to every mode. Web fetches can carry data out in URLs, so it is off by default. |
| `TASKWEAVE_DESKTOP_NOTIFY` | `false` | `true` shows a desktop notification when a job finishes. Only the job ID and terminal status are sent; a missing tool or failed notification is logged and never affects the job. |
| `TASKWEAVE_STREAM_OUTPUT` | `false` | `true` makes Claude jobs write their events to `stdout.txt` as they happen (`--output-format stream-json`) instead of one result document at the end, so the control center can show a live tail of a running job. The report, `get_research_result` and the size limit (`TASKWEAVE_MAX_STDOUT_BYTES`, which now bounds the whole stream) are unchanged. The stream is several times larger than the result, and its first event holds host details (workspace, home folder, user name), so the viewer and the live tail show only assistant text and tool names, never the raw events. Off by default. |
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
| `TASKWEAVE_MODELS` | empty (any model) | Comma-separated models a client may choose per job, for example `claude-opus-5-5,claude-sonnet-5-5`. With a list and no default, the first one is used. |
| `TASKWEAVE_DEFAULT_MODEL` | unset (the CLI's default) | Model used when the client does not choose one. Must be in `TASKWEAVE_MODELS` when that is set. |
| `TASKWEAVE_EFFORTS` | empty (any level) | Comma-separated effort levels a client may choose: `low`, `medium`, `high`, `xhigh`, `max`. |
| `TASKWEAVE_DEFAULT_EFFORT` | unset (the CLI's default) | Effort level used when the client does not choose one (passed as `--effort`). |
| `TASKWEAVE_MAX_COST_USD` | unset (no cap) | Spending cap per job in US dollars, passed to Claude as `--max-budget-usd`. |
| `TASKWEAVE_FALLBACK_MODEL` | unset | Model to fall back to when the chosen one is overloaded (`--fallback-model`). |
| `TASKWEAVE_<ID>_BIN`, `TASKWEAVE_<ID>_PASS_ENV`, `TASKWEAVE_<ID>_MODELS`, ... | unset | The same settings for another provider listed in `TASKWEAVE_PROVIDERS` (for example `TASKWEAVE_CODEX_BIN`). The unprefixed model settings above are Claude's. A cost cap the provider's CLI cannot enforce is refused unless `TASKWEAVE_<ID>_ALLOW_UNCAPPED=true`. See [docs/providers.md](docs/providers.md#enabling-and-configuring-providers). |
| `TASKWEAVE_PROFILE` | unset | Settings profile to start with (same as `--profile`). |
| `TASKWEAVE_CONFIG` | per-user `taskweave.toml` | Settings file to read profiles from (same as `--config`). |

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

Command line: `taskweave --transport stdio|http [--host 127.0.0.1] [--port 8080] [--profile NAME] [--config FILE]` (stdio is the default; the HTTP endpoint is `/mcp`). `taskweave doctor [--profile NAME] [--config FILE] [--json]` checks a setup without starting the server. `taskweave --transport stdio --setup-check` validates the whole configuration and serves over a temporary jobs folder that is deleted on exit, so a launcher can be proved without touching your real jobs, heartbeat or recovery. `taskweave run-test --workspace DIR --jobs-dir DIR [--claude-bin PATH] [--timeout SECONDS] [--max-cost USD]` runs the first-run test task (below) and prints one JSON line; the exit code is 0 only when it passed.

## Control center and settings profiles

`taskweave-control` opens a local page (`http://127.0.0.1:8765/`) with five sections (`--setup` opens the first one you need on a new machine):

- **Jobs**: the session viewer (see below). A picker in the header switches between the default jobs folder and each profile's jobs folder.
  In the control center a queued or running turn has a **Cancel job** button. The control center is a separate process from the MCP server, so the click writes a `cancel.request` file in the job's folder; the running server's watchdog notices it within about a second and cancels the job exactly as `cancel_research_job` does (the job ends `cancelled` with reason `cancelled_by_user`, and `metadata.json` records `cancel_source`: `control_center` or `mcp`). The server writes a small `server.json` heartbeat in the jobs folder every few seconds; if it is missing or stale the page says TaskWeave is not running and the job will be cancelled when it next starts. The read-only viewer has no cancel button. The control center cannot stop a process on its own, so a job whose server is down keeps running until the server returns.
  With `TASKWEAVE_STREAM_OUTPUT=true` a running turn also has a **Live** fold that shows the assistant's text and the names of the tools it calls, refreshed every two seconds (`GET /api/jobs/{id}/live?after=<byte offset>`, loopback only, at most a few KB per request). Tool inputs, tool results, reasoning and the start-up event are never sent.
- **Setup**: a four-step first-run wizard that opens by itself when no profile exists (and from the installer). It reuses the installer's starter profile if there is one.
  1. **Folders**: the workspace and the jobs folder, each typed, browsed (a server-side list of subfolders: directories only, no links, bounded, loopback and token only) or created for you, plus an optional Claude CLI path.
  2. **Checks**: the same cards as Health, run on the values before anything is saved.
  3. **Test task**: one button that sends a tiny request to your signed-in Claude Code and expects the exact reply `TASKWEAVE_TEST_OK`. It runs as `taskweave run-test` in its own process (the control center never runs jobs itself). The test is **read-only with no tools at all** (`--tools ""`; if the command cannot be built that way it is not run), uses only the folders and CLI path from the wizard (no model, effort, cost cap or data folder from your settings or environment), stops after 120 seconds, is capped at **$0.50** of model usage (`--max-budget-usd`, stated on the page before the click; one tiny request can cost about $0.25 because Claude Code creates its prompt cache, and a lower cap stops it with `error_max_budget_usd` before it replies), runs one at a time, and returns a short redacted result. It works in its own `onboarding-test` folder inside the jobs folder, which the Jobs list, retention and the restart scan ignore; the folder is deleted when the test passes and kept when it fails. A sign-in or rate-limit error says to try again. It needs a signed-in CLI: with an expired sign-in it reports the CLI's own message.
  4. **Connect**: saves the profile and shows the command that starts the server, then the registration snippet for **Claude Desktop** (`mcpServers` JSON with the installed `taskweave` path) or the command for **ChatGPT**. ChatGPT still needs a tunnel and a connector that you create yourself (see [Connect TaskWeave to ChatGPT](#connect-taskweave-to-chatgpt-using-the-openai-tunnel-client-windows)); the wizard does not automate that part.
- **Connect** (Windows): the machine side of [connecting ChatGPT through the OpenAI tunnel client](#connect-taskweave-to-chatgpt-using-the-openai-tunnel-client-windows). From Connect you can write the launcher, prove it, check the tunnel client, create the tunnel profile (tunnel-client 0.0.19 or newer, in a `tunnel-profiles` folder next to the launcher) and write the start script (Step 3f) that asks for your key in its own window. Its last step shows an advisory readiness light (the tunnel client's local `/readyz`, loopback only) and a first-job watcher: press Watch, send a prompt from ChatGPT, and a job created after that moment appears (only its short id, status, mode and time are shown, never the prompt or the report). A job in the folder shows that something submitted one; it counts as ChatGPT through the tunnel only if you sent the prompt from ChatGPT. It cannot create the tunnel, supply your runtime key (it is never typed into the page) or create the connector in ChatGPT, and a green check here proves none of those.
  1. **Launcher**: generates `taskweave-stdio.cmd` from a saved profile (settings written into it, or `--profile`/`--config`; the profile type refuses a settings file under `%LOCALAPPDATA%`), refuses paths a launcher cannot hold safely (quotes, line breaks, non-ASCII), never overwrites without asking (the old file is kept as `.bak`), and shows the tunnel command with the forward slashes it needs. **Prove the launcher** starts it exactly as the tunnel client will, with `--setup-check`, and requires exactly two MCP replies and every TaskWeave tool.
  2. **Tunnel client**: you give the path of the `tunnel-client.exe` you downloaded (TaskWeave never downloads or starts it by itself); the page runs `--version` and applies the version rules: below 0.0.17 the automated steps are refused, a newer version than the verified ones (0.0.17, 0.0.18, 0.0.19; for 0.0.19 only `--version` and `dev proxy`) is allowed with a note. **Offline check** runs `tunnel-client dev proxy` in front of the launcher (no key, no tunnel, no network) and sends an MCP `initialize`.
  Only a short list of commands is ever run, never through a shell, with keys and tokens removed from their environment; the control center makes no network request other than to the loopback address the offline proxy reports. The tunnel profile, starting the tunnel and the connector are still the manual steps below.
- **Settings**: create, edit and delete **profiles**. A profile holds a root folder, the workspace, read-only data folders, the jobs folder, the Claude CLI path, the permission cap, web access, concurrency, timeout, retention, and the model policy (allowed models, default model, allowed effort levels, default effort, cost cap per job, fallback model).
- **Health**: checks whether a profile (or the `TASKWEAVE_*` variables of the window that started the control center) is ready to run jobs. See [Health checks](#health-checks).

```bash
taskweave-control                       # settings file: $TASKWEAVE_CONFIG or the per-user taskweave.toml
taskweave-control --config D:/tw/taskweave.toml --port 8765
```

Profiles are saved in a TOML file (on Windows `%LOCALAPPDATA%\taskweave\taskweave.toml` by default; the previous version is kept as `taskweave.toml.bak`). For a server started by another program, such as a tunnel client, prefer a settings file next to its launcher, passed with `--config` to both `taskweave` and `taskweave-control`; see [Windows: a profile or settings file is not found](#windows-a-profile-or-settings-file-is-not-found) for why. Hand edits are fine:

```toml
[profiles.nifty]
root = 'G:\TaskWeave'
workspace = 'G:\Nifty'
jobs_dir = "jobs-nifty"            # relative to root
data_dirs = ['G:\MarketData']     # read_only jobs may also read these
max_permission_mode = "read_only"
models = ["claude-opus-5-5", "claude-sonnet-5-5"]
default_model = "claude-opus-5-5"
default_effort = "high"
max_cost_usd = 5.0
```

Start the server with a profile, for example in a tunnel launcher: `taskweave --profile nifty --transport stdio`. The Settings page shows this line for each profile.

- **Checks.** Saving runs the same checks as server start-up (the workspace must exist, the jobs folder must not be inside it, the default model must be an allowed one, and so on), and shows each problem next to its field. Nothing is saved until the profile is valid.
- **When changes apply.** Folders and server limits apply when the server next starts, so restart the tunnel client (it starts the server). Model, effort and cost-cap changes apply to the **next job** without a restart: the server re-reads them from its profile before each job. If the file has become unreadable, the values from start-up stay in force.
- **Environment wins.** Any `TASKWEAVE_*` variable set in the server's environment overrides the profile's value.
- **Per-job choices.** `start_research_job` accepts `model` and `effort`; values outside the profile's lists are rejected before a job is created. `list_providers` reports the allowed values and defaults under `job_choices`, and each job records its model, effort and cost cap in `metadata.json`.
- **Safety.** The control center listens on `127.0.0.1` only and must never be exposed through a tunnel. Unlike the viewer it can write the settings file and run the Claude CLI, so every change and every health check needs a per-run token embedded in the page and must come from the page itself (`Origin` check), and changes must be JSON; requests with a foreign `Host` header are refused. The HTTP auth token is never shown or stored in the settings file; keep it in the environment.

### Health checks

The **Health** section checks one setup at a time and marks each part *OK*, *Needs a look* or *Problem*, with what to do when something is wrong:

| Check | What it looks at |
|---|---|
| Profile settings | Whether the server would start with these settings (the same checks as start-up), and a summary of the permission cap, limits, models and effort. |
| Claude Code CLI (one card per enabled provider) | The CLI is found, answers `--version`, has the flags TaskWeave needs to enforce permission modes, and is signed in (`claude auth status`; only the signed-in state and method are shown, never the account). |
| Workspace | The folder exists and is not empty (Claude can only read files that are in it). |
| Data folders | Each read-only data folder exists and can be listed (the number of items is shown). None set is fine. |
| Jobs folder | The folder exists (or can be created), is outside the workspace, is writable (a temporary file is created and removed) and has at least 1 GB free. |
| Jobs | Running and queued jobs, jobs marked running whose process has gone (the server that ran them stopped; they are marked failed when it next starts), and failures in the last 24 hours. Each running or queued job has an *Open* button that shows it in Jobs. |

Checks run when you open the section, pick a setup or press *Check again*; they take a few seconds because they run the CLI. A profile is checked with its own values: variables set in a launcher can override them, and whether the tunnel client is running is not checked here (use its own health endpoint for that).

## Read-only data folders

Claude works in its workspace, but you can also let it read other folders, for example a market data folder you don't want to copy into the workspace. List them in `TASKWEAVE_DATA_DIRS`, or as *Read-only data folders* in a settings profile (one per line; a relative folder is resolved against the profile's root):

```text
TASKWEAVE_DATA_DIRS="G:\MarketData;G:\Filings"     # Windows: separated by ";"
TASKWEAVE_DATA_DIRS="/srv/market:/srv/filings"      # macOS and Linux: separated by ":"
```

- **Only `read_only` jobs get them.** A `read_only` job has no write or command tools at all, so a data folder cannot be changed. `read_write` and `full_repository` jobs run without the data folders: with Claude Code 2.1.286, rules that deny writes to an added folder did not stop `Write`, so TaskWeave never adds one to a job that can write.
- **How it works.** Each folder is passed to Claude Code with `--add-dir`. `--restricted` still applies: files outside the workspace and the data folders are refused, and so is a junction or symlink in a data folder that points elsewhere. Only Claude Code supports data folders in this release; jobs on other providers get none.
- **What clients see.** `start_research_job` returns the folder names under `data_folders` (not full paths), and the job's prompt lists the full paths so Claude can find them. Each job records the folders it got in `metadata.json`, and the Jobs view shows them.
- **Rules.** Each folder must exist and be an absolute path (after a profile's root is applied). A data folder must not contain, or be inside, the jobs folder, since a job could otherwise read other jobs' prompts and reports. A folder inside the workspace is ignored with a warning, because jobs can already read it. At most 20 folders. Changes apply when the server next starts.

## Working folders

The workspace is the one folder Claude works in by default. To work in other folders, each with its own highest permission mode, list them as **named working folders**. A job chooses one **by name** (never by path), and Claude then runs with that folder as its working directory, so write access exists only there.

```text
TASKWEAVE_FOLDERS="nifty|read_only|G:\Nifty;site|read_write|G:\Site"     # Windows: entries separated by ";"
TASKWEAVE_FOLDERS="nifty|read_only|/srv/nifty:site|read_write|/srv/site"  # macOS and Linux: separated by ":"
```

Each entry is `name|mode|path`. In a settings profile, use the *Working folders* rows in the control center (Settings): a name, the highest mode, and the path. A client passes `folder="nifty"` to `start_research_job`; with no folder, or `workspace`, the job runs in the workspace as before.

- **Two limits apply.** A job's mode must not exceed the folder's mode **and** the server's permission cap (`TASKWEAVE_MAX_PERMISSION_MODE`). A `read_only` folder can never be written, whatever the client asks. A request above either limit is rejected before a job starts, and the mode is checked again when a queued job launches.
- **One working folder per job.** Mixed access inside one job (write here, read-only there) is not offered: Claude Code 2.1.286 did not enforce deny rules for extra folders, so only the working folder can be writable. Read-only reference folders stay available through `TASKWEAVE_DATA_DIRS` to `read_only` jobs.
- **What clients see.** `list_providers` lists each folder under `job_choices` > `folders` with its name and highest mode (no path), and `start_research_job` returns the `folder` used. Each job records the folder name in `metadata.json`.
- **Rules.** Names use letters, digits, `-` and `_` (up to 40) and are unique; `workspace` is taken. Each path must exist and be absolute (after a profile's root is applied) and must not contain, or be inside, the jobs folder. At most 20 folders. The Health section lists them. Changes apply when the server next starts, and a launcher written by the Connect page carries them, so write it again after changing them.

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

**The easy way.** In the control center's Setup wizard, open **Connect** and choose **Claude Desktop**. The page finds `claude_desktop_config.json`, shows a preview (the command and arguments it will add, and the names of the other servers, never their values), and **Add to Claude Desktop** writes the entry after keeping a byte-for-byte backup. Quit Claude Desktop completely first, including from the system tray, and start it again afterwards. The page shows the backup name; put it back to undo.

The button writes the entry for the saved profile, so the workspace and Claude CLI path in that profile are used:

```json
{
  "mcpServers": {
    "taskweave": {
      "command": "/absolute/path/to/venv/bin/taskweave",
      "args": ["--profile", "taskweave", "--transport", "stdio"]
    }
  }
}
```

Add `"--config", "/absolute/path/to/taskweave.toml"` after the profile name when the profile is in a non-default settings file. `command` is the `taskweave` command from your [install](#install) (on Windows, `C:\\TaskWeave\\venv\\Scripts\\taskweave.exe`). Set the Claude CLI path in the profile if Claude Desktop starts with a smaller `PATH` than your shell. Adding the entry by hand is the fallback: edit the file Claude Desktop opens from **Settings, Developer, Edit Config**. On Linux, Claude Desktop is not an official application, so the button is hidden and this snippet is the only way.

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

## Connect TaskWeave to ChatGPT using the OpenAI tunnel client (Windows)

This connects ChatGPT to TaskWeave on your own Windows PC without opening an inbound port:

```text
ChatGPT ──► OpenAI ◄── tunnel-client (on your PC, outbound HTTPS only) ──stdio──► taskweave ──► claude.exe
```

The OpenAI tunnel client starts TaskWeave itself and talks to it over **stdio**, so you do not need `--transport http` or `TASKWEAVE_AUTH_TOKEN` for this setup. There are two separate pieces, and you need both:

1. **The tunnel runtime on your PC** (`tunnel-client run`). A healthy tunnel does **not** create anything in ChatGPT by itself.
2. **A custom MCP connector in ChatGPT** that uses that tunnel. You create it once, by hand, while the tunnel is running.

These steps were tested on Windows 11 with tunnel-client 0.0.17 and 0.0.18. Version 0.0.19 (released 2026-10-30) restarts a stdio child that exits instead of shutting the client down. Offline only, these were re-run on it (the zip's SHA-256 matched what GitHub reports): `--version`, `init`, `profiles list`, `doctor` (exit code 2 on failure), the generated profile's `tunnel_id`, `api_key` and `listen_addr` lines, `dev proxy` in front of a launcher, and `MCP_STDIO_FAILURE_POLICY=exit` through `dev proxy`. Note that 0.0.19 keeps profiles in `~/.config/tunnel-client` by default (0.0.17 and 0.0.18 used `%APPDATA%\tunnel-client`); Connect always passes `--profile-dir`. Not re-run on it: `/readyz` and a real `run` (they need a key and a tunnel); the rest of this guide was not re-tested on 0.0.19, and where it describes the old behavior it says so. OpenAI's pages and ChatGPT's menu labels change over time, so when they differ from this guide, follow the official documentation: [Secure MCP Tunnel guide](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) and the [openai/tunnel-client](https://github.com/openai/tunnel-client) repository. `tunnel-client.exe help quickstart` and `tunnel-client.exe help troubleshooting` print the current links and commands for the version you have.

### Prerequisites

- **TaskWeave** installed in its own virtual environment (see [Install](#install)). This guide uses `C:\TaskWeave\venv`.
- **Claude Code** installed and signed in, as the native `claude.exe` (not a `.cmd` shim). `claude -p "Reply with exactly BRIDGE_JOB_OK. Do not use tools."` prints `BRIDGE_JOB_OK`.
- **The OpenAI tunnel client** (`tunnel-client.exe`). Step 3a shows which file to download and where to put it.
- **On the OpenAI Platform (organization settings):** a tunnel, whose **tunnel ID** you can see in Tunnels management, and a **runtime API key** for the tunnel client. Running the tunnel client and selecting the tunnel in ChatGPT need the *Tunnels Read + Use* permissions; creating or editing a tunnel needs *Tunnels Read + Manage*. An organization owner or RBAC administrator grants these. A new role can take up to 30 minutes to take effect.
- **In ChatGPT:** a plan and workspace in which you are allowed to add custom MCP servers. Which plans offer this, and whether a workspace admin has to allow it, is decided by OpenAI and your admin; check the official guide. The tunnel must be associated with that ChatGPT workspace, not only with a Platform organization.
- **A dedicated folder for the first test.** This guide uses:

  ```text
  C:\TaskWeave\
    venv\                    TaskWeave's virtual environment (from Install)
    taskweave-stdio.cmd      the launcher (Step 2)
    workspace\               a DISPOSABLE folder Claude may read; create it now
    jobs\                    job folders; created on first start
    taskweave-stderr.log     TaskWeave's warnings and errors; created on first start
    tunnel-client\           tunnel-client.exe, cloudflared.exe and their files (Step 3a)
  ```

  The tunnel client keeps its profile (configuration) file in `%APPDATA%\tunnel-client\`, not in this folder (Step 3c).

  Put one harmless file in it, for example `C:\TaskWeave\workspace\readme.txt` containing `hello from the disposable workspace`. Do not point the first test at a real project.

### Step 1: Verify TaskWeave locally

```powershell
C:\TaskWeave\venv\Scripts\taskweave.exe --version
C:\TaskWeave\venv\Scripts\taskweave.exe --help
```

**Success:** `taskweave <version>`, and the help lists `--transport {stdio,http}`.

Now run one MCP handshake over stdio by hand. Paste this into the same PowerShell window; it sends `initialize` and `tools/list` and prints what TaskWeave writes to stdout:

```powershell
$env:TASKWEAVE_WORKSPACE = "C:\TaskWeave\workspace"
$env:TASKWEAVE_JOBS_DIR = "C:\TaskWeave\jobs"
$mcpCheck = @(
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"check","version":"0"}}}',
  '{"jsonrpc":"2.0","method":"notifications/initialized"}',
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
)
$out = $mcpCheck | C:\TaskWeave\venv\Scripts\taskweave.exe --transport stdio
$out.Count
($out[0] | ConvertFrom-Json).result.serverInfo
($out[1] | ConvertFrom-Json).result.tools.name
Remove-Item Env:TASKWEAVE_WORKSPACE, Env:TASKWEAVE_JOBS_DIR
```

**Success:** `2` (exactly two lines on stdout), `name TaskWeave` with `version 0.1.0`, and the eight tool names. TaskWeave writes **only MCP messages to stdout**; its warnings and errors go to stderr, so they appear in the console here but are not part of `$out`. If `$out` holds anything other than JSON lines, the MCP client will fail to parse it.

**If it fails:** a configuration problem prints `Invalid TaskWeave configuration:` with every problem listed (for example a missing workspace or `claude.exe` not found) and exits with code 2. Fix those first. Nothing in the later steps can work until this one does.

### Step 2: Create the launcher

The tunnel client starts exactly one command and TaskWeave reads its settings from environment variables, so a small `.cmd` file sets them in one place. Copy [`examples/windows/taskweave-stdio.cmd`](examples/windows/taskweave-stdio.cmd) to `C:\TaskWeave\taskweave-stdio.cmd`. It contains:

```bat
@echo off
rem TaskWeave stdio launcher for MCP clients that start a command (such as the OpenAI tunnel client).
rem Print NOTHING to stdout in this file: stdout carries the MCP protocol.
rem Copy this file into the folder that holds your TaskWeave venv, then adapt the values below.
setlocal
set "ROOT=%~dp0"

rem The only folder Claude works in. It must already exist. Use a disposable folder for the first test.
set "TASKWEAVE_WORKSPACE=%ROOT%workspace"
rem Job folders (prompts, reports, metadata). Created if missing. Must not be inside the workspace.
set "TASKWEAVE_JOBS_DIR=%ROOT%jobs"
rem Uncomment and set when claude.exe is not on the PATH this launcher sees. Use the native claude.exe, not a .cmd shim.
rem set "TASKWEAVE_CLAUDE_BIN=C:\path\to\claude.exe"
rem Highest mode any caller may request: read_only, read_write or full_repository. Start with read_only.
set "TASKWEAVE_MAX_PERMISSION_MODE=read_only"
set "TASKWEAVE_MAX_CONCURRENT=1"
set "TASKWEAVE_JOB_TIMEOUT_SECONDS=1800"

rem Startup errors and warnings (stderr) are appended to a log file next to this launcher.
"%ROOT%venv\Scripts\taskweave.exe" --transport stdio %* 2>>"%ROOT%taskweave-stderr.log"
exit /b %ERRORLEVEL%
```

- `%~dp0` is the launcher's own folder, so the paths stay correct wherever you put `C:\TaskWeave`. Adapt the folder names and values to your setup; none of them are required defaults.
- **Keep `TASKWEAVE_MAX_PERMISSION_MODE=read_only` for the first run.** It is the most any ChatGPT user of this connector can request (see [Permission modes](#permission-modes)).
- `@echo off` and the absence of any `echo` matter: anything the launcher prints to stdout corrupts the MCP stream.
- stderr goes to `taskweave-stderr.log`, because the tunnel client may not show it anywhere you will look.
- `%*` passes extra arguments through. The tunnel client adds none; the control center's **Connect** page adds `--setup-check` to prove the launcher without touching your real jobs folder, and you can do the same by hand (Step 2's check below).
- TaskWeave reads these settings only when it starts. After you edit the launcher, restart the tunnel client.

**Alternative: a settings profile instead of variables.** If you would rather manage these values in the [control center](#control-center-and-settings-profiles), keep a settings file **next to the launcher** and start TaskWeave with `--profile` and `--config`. Remove the `set "TASKWEAVE_..."` lines when you do, because environment variables override the profile:

```bat
@echo off
setlocal
set "ROOT=%~dp0"
"%ROOT%venv\Scripts\taskweave.exe" --profile chatgpt --config "%ROOT%taskweave.toml" --transport stdio %* 2>>"%ROOT%taskweave-stderr.log"
exit /b %ERRORLEVEL%
```

Create the profile with `C:\TaskWeave\venv\Scripts\taskweave-control.exe --config C:\TaskWeave\taskweave.toml` (Settings, *New profile*, name `chatgpt`, workspace `C:\TaskWeave\workspace`, jobs folder `C:\TaskWeave\jobs`). Do not rely on the default settings file in `%LOCALAPPDATA%` here: if you start the tunnel client from the Microsoft Store version of PowerShell, TaskWeave cannot see that folder (see [Windows: a profile or settings file is not found](#windows-a-profile-or-settings-file-is-not-found)). Model, effort and cost-cap changes made in the control center then apply to ChatGPT's next job without restarting the tunnel client; folder and limit changes still need a restart.

Run the Step 1 check again through the launcher, exactly the way the tunnel client will start it (note the forward slashes):

```powershell
$out = $mcpCheck | cmd.exe /d /c C:/TaskWeave/taskweave-stdio.cmd
$out.Count
```

**Success:** `2`, as in Step 1. **If it prints `0`:** read `C:\TaskWeave\taskweave-stderr.log`. **If it prints more than `2`:** something in the launcher is echoing to stdout.

### Step 3: Install, configure and start the tunnel client

This step has seven parts. 3a to 3e are done once per machine; 3f and 3g are how you start and check the tunnel every time (see "Every time you start the tunnel" at the end of this step).

**3a. Get the tunnel client.** On the [openai/tunnel-client releases page](https://github.com/openai/tunnel-client/releases), open the latest release and download **`tunnel-client-v<version>-windows-amd64.zip`** (`-windows-arm64.zip` on an ARM PC). Take this full download, not the smaller `tunnel-client-runtime-...` files: it contains `tunnel-client.exe`, the `cloudflared.exe` it runs beside it, and the local admin page this guide uses. Extract the whole zip into `C:\TaskWeave\tunnel-client\` and keep the files together.

In PowerShell, store the path once per window (a quoted path must be run with the call operator `&`) and check the program starts:

```powershell
$tc = "C:\TaskWeave\tunnel-client\tunnel-client.exe"
& $tc --version
```

**Success:** a version line such as `0.0.18+...`. These executables are not code-signed, so Windows SmartScreen may warn the first time; only continue if you downloaded the zip from the official `openai/tunnel-client` releases page. To check the download, compare `(Get-FileHash <zip>).Hash` with the SHA-256 GitHub shows next to the file on the release page.

**3b. Provide the runtime API key without writing it into a file.** The profile refers to the key by environment variable name only. Set it in the **same PowerShell window** you will run the tunnel client from:

```powershell
$env:CONTROL_PLANE_API_KEY = Read-Host -MaskInput "Runtime API key"   # PowerShell 7; in Windows PowerShell 5.1 drop -MaskInput
```

This lasts only for that window: a new window needs it again. Use the runtime key, never an admin key. The tunnel client also accepts `file:C:/path/to/key.txt` instead of `env:...` if you prefer a file that only your account can read. Never put a literal key in a profile, a launcher, a script you share or a repository.

**3c. Create the profile.** A profile is a YAML file that tells the tunnel client which tunnel to serve and which command starts TaskWeave. Create one from the stdio sample with your tunnel ID:

```powershell
& $tc init --sample sample_mcp_stdio_local --profile taskweave --tunnel-id <your-tunnel-id> --mcp-command "cmd.exe /d /c C:/TaskWeave/taskweave-stdio.cmd"
```

- The name after `--profile` is yours to choose (this guide uses `taskweave`; any name works, for example `claude-bridge`). It becomes the file `%APPDATA%\tunnel-client\<name>.yaml`, and every later command refers to the profile by the same name: `--profile taskweave` reads `%APPDATA%\tunnel-client\taskweave.yaml`.
- `& $tc profiles list` shows every profile and its file path.
- `init` will not overwrite an existing profile (`profile "taskweave" already exists; pass --force to replace it`). To change a profile, edit its file, for example `notepad "$env:APPDATA\tunnel-client\taskweave.yaml"`, then rerun 3e.
- You can also write the file by hand: save the YAML below as `%APPDATA%\tunnel-client\<name>.yaml` with your own values.

The profile looks like this, with your own tunnel ID:

```yaml
config_version: 1
control_plane:
  base_url: "https://api.openai.com"
  tunnel_id: "tunnel_<your-tunnel-id>"
  api_key: "env:CONTROL_PLANE_API_KEY"
health:
  listen_addr: "127.0.0.1:8080"
admin_ui:
  open_browser: false
log:
  level: info
  format: json
mcp:
  commands:
    - channel: main
      command: "cmd.exe /d /c C:/TaskWeave/taskweave-stdio.cmd"
```

**Windows paths in `command`: use forward slashes.** The tunnel client splits `command` the way a Unix shell does, where `\` is an escape character, so `C:\TaskWeave\taskweave-stdio.cmd` reaches Windows as `C:TaskWeavetaskweave-stdio.cmd` and fails with *"is not recognized as an internal or external command"*. `C:/TaskWeave/taskweave-stdio.cmd` works. For a path with spaces, put double quotes around the path inside the command, for example `--mcp-command 'cmd.exe /d /c "C:/My Tools/TaskWeave/taskweave-stdio.cmd"'` (in PowerShell). `cmd.exe /d` skips any AutoRun commands configured for `cmd.exe`, which could otherwise print to stdout. One launcher is enough; a second wrapper `.cmd` that `call`s the first one is not needed.

The health listener `127.0.0.1:8080` belongs to the tunnel client (it has nothing to do with TaskWeave's own HTTP port, which this setup does not use). Keep it on `127.0.0.1`: do not change it to `:8080` or `0.0.0.0`, and do not enable remote UI access. If port 8080 is already in use, pick another loopback port.

**3d. Recommended: dry-run the command through the tunnel client, offline.** `tunnel-client dev proxy` runs an in-memory control plane on your PC, so it needs no key, no tunnel ID and no network. It starts TaskWeave with the same command-splitting rules as the real tunnel, and it is the only check here that proves the launcher path in your profile works:

```powershell
& $tc dev proxy --mcp-command "cmd.exe /d /c C:/TaskWeave/taskweave-stdio.cmd" --print-json --duration 60s
```

It prints JSON with an `mcp_url`. In a second PowerShell window:

```powershell
'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"check","version":"0"}}}' | Set-Content -NoNewline init.json
curl.exe -s -X POST "<mcp_url from the JSON>" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" --data-binary "@init.json"
```

**Success:** a JSON reply containing `"serverInfo":{"name":"TaskWeave","version":"0.1.0"}`. A `502 Bad Gateway`, or a log line saying `stdio MCP command failed`, means the command could not start: check the slashes, the launcher path and `taskweave-stderr.log`.

**3e. Validate the profile** (before starting the tunnel, in the window where you set the key):

```powershell
& $tc doctor --profile taskweave --explain
```

**Success:** a list of `CHECK ... PASS` lines (some `SKIP` lines are normal for a stdio command), then `RESULT ok` and `NEXT   tunnel-client run --profile taskweave`. A failure ends in `RESULT fail` and a `FAILED_CHECKS` line naming the checks to fix. `--explain` says why a failed check matters and what to change. What `doctor` does **not** prove: it checks that the key variable is set, not that the key is valid (a wrong key fails only when `run` connects), and it checks that `cmd.exe` exists, not that your launcher file exists (3d checks that).

| `doctor` says | Meaning and fix |
|---|---|
| `control_plane_api_key FAIL ... environment variable "CONTROL_PLANE_API_KEY" is not set` | The key is not set in **this** window. Do 3b here. |
| `health_listener FAIL ... bind: Only one usage of each socket address` | Port 8080 is taken. Usually the tunnel client is already running (check with 3g); otherwise another program uses the port: change `listen_addr` in the profile to another `127.0.0.1` port and use that port in 3g. |
| `profile_load FAIL ... cannot find the file specified` | No file `%APPDATA%\tunnel-client\<name>.yaml` for the name you passed. Check the name with `& $tc profiles list`. |
| `invalid tunnel ID` (from `init` or `doctor`) | A tunnel ID is `tunnel_` followed by 32 lowercase letters or digits, sometimes with a 4-character namespace in between (`tunnel_<namespace>_<32 characters>`). Copy it again from Tunnels management. |

**3f. Start the tunnel client.** In the window where you set the key (3b):

```powershell
& $tc run --profile taskweave
```

`run` stays in the foreground and prints log lines; leave this window open for as long as ChatGPT should reach TaskWeave. Closing it, or pressing Ctrl+C, stops the tunnel and the TaskWeave process it started. The tunnel client starts TaskWeave itself: do not start `taskweave` separately.

**3g. Check that it is running and ready.** From a **second** PowerShell window:

```powershell
curl.exe -i http://127.0.0.1:8080/readyz
```

**Success** looks like this (the date differs):

```text
HTTP/1.1 200 OK
Content-Type: text/plain; charset=utf-8
Date: ...
Content-Length: 5

ready
```

Type `curl.exe`, not `curl`: in Windows PowerShell 5.1, `curl` is a different command (`Invoke-WebRequest`) with different options.

| `/readyz` result | Meaning and fix |
|---|---|
| `HTTP/1.1 200 OK` and `ready` | The tunnel client is running and its startup checks have passed. Go on to Step 4. |
| `curl: (7) Failed to connect to 127.0.0.1:8080 ... Could not connect to server` | Nothing is listening: the tunnel client is not running, or the profile uses another port. Look at the `run` window. If it stopped by itself, read `C:\TaskWeave\taskweave-stderr.log` (see below). |
| Any other status, with a short reason in the body | It is running but not ready yet. The reason says which startup check is pending or failed; wait a few seconds and retry, then look at the `run` window. |

More detail, from the same second window: `curl.exe -i http://127.0.0.1:8080/healthz` (`200` and `live` only means the process is up), `curl.exe -s "http://127.0.0.1:8080/health?details=true"` (MCP, polling and queue status), and `& $tc health --port 8080`. The local admin page `http://127.0.0.1:8080/ui` shows status, channel routing and logs. With a stdio command the tunnel can report ready before ChatGPT has made its first call; that is normal.

**If it is not ready:** look at the `run` window and the admin page, export the recent (redacted) logs with `curl.exe -fsSJO "http://127.0.0.1:8080/api/logs/export?minutes=30"`, and read `C:\TaskWeave\taskweave-stderr.log`. **If TaskWeave exits, the tunnel client shuts itself down** (0.0.17 and 0.0.18; from 0.0.19 it restarts the process instead, so a broken launcher can loop quietly: set `MCP_STDIO_FAILURE_POLICY=exit` in the window that runs the client to get the shutdown back. On the older versions its log says `stdio MCP command failed; requesting tunnel-client shutdown`); the reason is in `taskweave-stderr.log`, usually a configuration error from Step 1.

**Every time you start the tunnel** (after a reboot, or after closing the window), repeat only 3b, 3f and 3g:

```powershell
# Window 1: start the tunnel client and leave this window open
$tc = "C:\TaskWeave\tunnel-client\tunnel-client.exe"
$env:CONTROL_PLANE_API_KEY = Read-Host -MaskInput "Runtime API key"
& $tc run --profile taskweave

# Window 2: check it is ready (expect HTTP/1.1 200 OK and "ready")
curl.exe -i http://127.0.0.1:8080/readyz
```

The ChatGPT connector (Step 4) is created once and reconnects to the tunnel by itself whenever the tunnel client is running.

### Step 4: Create the ChatGPT connector

Do this while `tunnel-client run` is running and `/readyz` returns 200. Follow the current [official steps](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels); at the time of writing they are:

1. Open ChatGPT's connector settings (`https://chatgpt.com/#settings/Connectors`; the section may be named Connectors, Apps or Plugins).
2. Add a custom MCP server (connector).
3. Under **Connection**, choose **Tunnel**, then select your tunnel from the list or paste its tunnel ID.
4. TaskWeave over stdio does not use OAuth, so no MCP authentication needs to be configured for it.
5. Read the risk warning, confirm it, and create the connector.

**Success:** the connector shows the eight TaskWeave tools (`start_research_job`, `check_research_job`, `get_research_result`, `cancel_research_job`, `list_research_jobs`, `list_job_artifacts`, `get_job_artifact`, `list_providers`).

The tunnel ID identifies your tunnel. It is not a credential: using the tunnel needs the runtime key and organization permissions. Still, treat it as private configuration and do not publish it. The runtime API key **is** a secret.

| Problem | What to check |
|---|---|
| No option to add a custom MCP server | Your plan or workspace does not allow custom MCP connectors, or an admin has not enabled them. Ask your workspace admin; see the official guide for which plans support it. |
| Your tunnel is not in the list | The tunnel is associated with the wrong ChatGPT workspace (a tunnel tied only to a personal Platform organization does not appear in a business workspace; add the workspace in Platform tunnel settings). You lack *Tunnels Use*. You selected a different Platform organization. Role changes can take up to 30 minutes. |
| "Tunnels access required" | Confirm the Platform organization, then ask an owner or RBAC administrator for the role. |
| Discovery fails, or no tools appear | `tunnel-client run` has stopped, or `/readyz` is not 200. Rerun `doctor --profile taskweave --explain`. Check `taskweave-stderr.log`. |
| Old or missing tools after an upgrade | Refresh or reconnect the connector in ChatGPT so it reloads the tool list. |

### Step 5: Run a safe end-to-end test

Ask ChatGPT, in plain words, to use the TaskWeave tools. For example:

1. **Tools are there.** "List the TaskWeave tools you can use." All eight appear.
2. **Start a read-only job.** "Use TaskWeave `start_research_job` with the prompt: *Read readme.txt in the workspace and summarize it in one sentence. Do not modify anything.*" It returns a `job_id` within seconds, with `permission_mode: read_only`.
3. **Poll.** "Check that job until it is no longer queued or running." It ends `completed`. Each call returns quickly; the job runs in the background.
4. **Get the result.** "Get the result of that job." Expect `status: completed`, `return_code: 0`, a report that summarizes the file, `report_persisted: true` and `artifacts_finalized: true`. On disk, `C:\TaskWeave\jobs\<job_id>\` holds `metadata.json`, `prompt.txt`, `stdout.txt`, `stderr.txt`, `report.txt` and `artifacts.json`.
5. **Cancel.** Start another read-only job with a longer task (for example "*Read every file in the workspace and write a detailed report*"), then immediately ask ChatGPT to cancel it. Expect `status: cancelled`, `reason: cancelled_by_user`, `termination_pending: false`, and a persisted report. If the job finished before the cancel arrived, it stays `completed`; that is not an error.
6. **Write access (optional, test instance only).** Only on a disposable instance, and only if you deliberately want to test writes: set `TASKWEAVE_MAX_PERMISSION_MODE=read_write` in the launcher and restart the tunnel client. Ask for a job with `permission_mode: "read_write"` that creates `taskweave-write-smoke-test.txt` containing one known line, then a `read_only` job that reads it back. Afterwards set the ceiling back to `read_only` and restart the tunnel client again.
7. **What the modes mean.** A job asks for a mode (`permission_mode`, default `read_only`); the operator's launcher sets the **ceiling** (`TASKWEAVE_MAX_PERMISSION_MODE`). A request above the ceiling is rejected before any job is created, with `permission_mode 'read_write' is not permitted on this server (maximum: 'read_only')`. That is the control working, not a fault. Raising the ceiling lets **every** user of the connector request that mode. `read_write` means Claude may create and edit files inside the workspace. It does not mean shell access, deleting, renaming or moving files, or access outside the workspace, and it is not an OS sandbox (see the Security section at the top of this README).
8. **A follow-up in the same thread.** In the same chat, ask a follow-up and ask ChatGPT to pass the `thread_id` from the first job. The new job returns the same `thread_id` with `turn: 2`, and `taskweave-viewer` (or the control center's Jobs section) shows both as one conversation. Claude does not remember the first turn, so the follow-up prompt must repeat any context it needs.
9. **A file back.** "Use TaskWeave to read readme.txt and return its lines as a CSV file with columns `line_number,text`." The result's report contains `[Artifact saved: ....csv ...]`, `artifacts` lists the file, and ChatGPT can fetch it with `get_job_artifact`. Claude returns the file inside its report, so this works in `read_only`.
10. **Model and effort (optional).** Ask for a job with `model: "claude-sonnet-5-5"` and `effort: "low"`. The result and `metadata.json` record both. If the server restricts models or effort (`TASKWEAVE_MODELS`, `TASKWEAVE_EFFORTS`, or the profile's lists), a value outside them is rejected before a job is created; `list_providers` shows what is allowed under `job_choices`.

**Keep one server process for a job's whole life.** The tunnel client starts TaskWeave once and keeps it running, so polls from later ChatGPT messages reach the same server. If you script your own tests, keep one MCP session open for start, polling and result. A test that starts a fresh server for every call can kill the job it just started: the MCP Python SDK's stdio client, for example, ends the server's whole process tree on Windows when its session closes. The next server then correctly reports that job as `failed` with reason `server_restarted`. Restarting the tunnel client itself does not do this: in testing, a job that was running when the tunnel client stopped kept running and was re-attached by the next TaskWeave process.

### Troubleshooting by layer (Windows and ChatGPT)

Work from the top down and do not move on until a layer works.

| Layer | How to check | Success looks like | If it fails |
|---|---|---|---|
| 1. Claude CLI and sign-in | `claude -p "Reply with exactly BRIDGE_JOB_OK. Do not use tools."` and `where claude` | `BRIDGE_JOB_OK`; `where` lists a `claude.exe` | Sign in again, or install the native CLI. Set `TASKWEAVE_CLAUDE_BIN` to `claude.exe` if only a `.cmd` shim is on `PATH`. |
| 2. TaskWeave MCP startup | Step 1 handshake | 2 JSON lines, `TaskWeave` `0.1.0`, eight tools | Fix every item under `Invalid TaskWeave configuration:` (exit code 2). |
| 3. Launcher and stdout/stderr | Step 2 handshake through `cmd.exe /d /c C:/TaskWeave/taskweave-stdio.cmd` | The same 2 lines | `0` lines: read `taskweave-stderr.log`. More lines: something echoes to stdout. |
| 4. Tunnel: profile, key, health, logs | `doctor --profile taskweave --explain`, then `run`, `/healthz`, `/readyz`, `/ui` | All checks pass; both endpoints return 200 | Key variable unset in this window, wrong tunnel ID, missing *Tunnels Read + Use*, backslashes in `command`, port 8080 in use. If the tunnel client stops by itself (`stdio MCP command exited ... exit status 2`), TaskWeave could not load its settings: read `taskweave-stderr.log`, or run the launcher by hand in the same window (`$null \| cmd /d /c C:/TaskWeave/taskweave-stdio.cmd`) to see the message. `Profile '...' was not found ... (profiles: none)`: see [Windows: a profile or settings file is not found](#windows-a-profile-or-settings-file-is-not-found). |
| 5. ChatGPT connector | Step 4 | Connector created; eight tools listed | Plan or workspace permissions, tunnel's workspace association, role propagation (up to 30 minutes), tunnel client not running. |
| 6. Job lifecycle | Step 5; `C:\TaskWeave\jobs\<job_id>\metadata.json` | `completed`, `return_code: 0`, `report_persisted: true` | `get_research_result` works after any failure: read `reason`, `error` and `stderr`. `permission_mode ... is not permitted`: ceiling (see Step 5, item 7). `failed_to_start` / `cli_missing_required_flags`: layer 1. `timed_out`: raise `TASKWEAVE_JOB_TIMEOUT_SECONDS` or narrow the task. `server_restarted`: the TaskWeave process and the job's process both stopped while the job was running (see "Keep one server process"). |

The general [Troubleshooting](#troubleshooting) and [Job lifecycle and restarts](#job-lifecycle-and-restarts) sections apply as well.

**What has and has not been verified.** On Windows 11 with tunnel-client 0.0.17: the forward-slash and quoting rules, the launcher, and the offline `dev proxy` round trip, including a job's completion, cancellation, permission-ceiling rejection and re-attachment after the tunnel client restarted; and, separately, live ChatGPT sessions through a real tunnel (Steps 4 and 5, including the optional write test), the last one with the released 0.1.0 wheel. With tunnel-client 0.0.18, offline only: `init`, `profiles list`, `doctor` (the messages quoted above), `/readyz`, the forward-slash and backslash behavior, and a job's completion, cancellation and ceiling rejection through `dev proxy`. With tunnel-client 0.0.19, offline only: `init --profile-dir`, `profiles list --json`, `doctor`, the profile layout and the exit policy through `dev proxy` (see the note at the start of this guide). Not verified by these tests: `/readyz` and `run` on 0.0.19, the start script's key prompt with a real key, a clean-machine install by a new user, the tunnel client on macOS or Linux, timeouts and server-restart recovery through a real tunnel, and any ChatGPT plan or workspace configuration other than the one used.

## Job lifecycle and restarts

- Job state is written to `<jobs dir>/<job_id>/metadata.json` on every change and reloaded at startup.
- On restart: queued jobs are re-queued; a running job whose process is still alive and verified (same PID and start time) is re-attached and keeps its timeout; any other running job becomes `failed` with reason `server_restarted`.
- If a recovery outcome cannot be written to `metadata.json`, `check_research_job` and `get_research_result` expose `recovery_pending: true`, `recovery_desired_status`, `recovery_desired_reason`, and `recovery_persistence_error`. The degraded recovery state exists only in memory: the old on-disk `metadata.json` is left unchanged as the basis for retry on a later restart. Recovery is not durably recorded while filesystem writes fail, and the job is not reported as successfully recovered.
- On timeout the whole process tree is killed, the job becomes `timed_out`, and partial output is kept.
- Output is written when Claude exits unless `TASKWEAVE_STREAM_OUTPUT=true` is set; with it, `stdout.txt` grows while the job runs and the control center shows a live tail. MCP clients still get the report only when the job ends.

## Threads

Every job belongs to a **thread**: the turns of one client conversation. `start_research_job` returns a `thread_id`; a client that passes it back on the next call adds that job to the same thread as the next turn (`turn` 2, 3, …). Omit it to start a new thread. An unknown or malformed `thread_id` is rejected before a job is created; when retention has removed every job of a known thread, the error code is `thread_expired` and the message names the retention period, while a never-seen id gets `thread_not_found`. The `thread_id` and `turn` are stored in `metadata.json` and returned by `check_research_job`, `get_research_result` and `list_research_jobs`.

A thread only groups jobs for review. Each job still starts a fresh Claude session that does not remember earlier turns, so a follow-up prompt must carry the context it needs. MCP clients do not tell the server which conversation a call came from, so grouping relies on the client passing `thread_id` back; the tool description asks it to.

**Opt-in carry-over.** `start_research_job(..., thread_id=..., carry_context=true)` prepends the tail of the previous completed turn's report from the same thread (up to a few thousand characters). The block is clearly fenced, labelled as untrusted prior model output, redacted, and shortened further if needed to respect `TASKWEAVE_MAX_PROMPT_CHARS`. It is off by default. If the previous turn is still queued or running, failed, timed out, cancelled, has no saved report, or the thread has expired, the request is rejected with `error_code: carry_context_unavailable` before a job is created; the server never silently sends empty context. If the new job's `permission_mode` is broader than the one that produced the report (for example a `read_write` follow-up after a `read_only` analysis), the context is still carried and the response adds `carry_context_warning`: the report is untrusted model output, so check it before relying on it for changes. The new job records `carry_context_from`, `carry_context_from_mode` and `carry_context_chars` in `metadata.json`. A design note comparing this with CLI session resume lives with the other architecture notes.

## Session viewer (read-only web UI)

Every job folder holds `prompt.txt`, `stdout.txt`, `stderr.txt`, `metadata.json`, `artifacts.json`, and optionally generated files under `artifacts/`. To read them as conversations without opening each folder:

```bash
taskweave-viewer                       # uses TASKWEAVE_JOBS_DIR or the default jobs dir
taskweave-viewer --jobs-dir /path/to/jobs --port 8765
```

The same view is the **Jobs** section of the [control center](#control-center-and-settings-profiles) (`taskweave-control`), which adds a picker for each profile's jobs folder; `taskweave-viewer` is the read-only version on its own.

It opens `http://127.0.0.1:8765/` with a thread list on the left (latest activity first, status of the latest turn, turn count, total cost, first prompt). The selected thread is shown as a timeline: for each turn, the client's request (**ChatGPT → Claude**, with its permission mode and any attachment names) followed by **Claude**'s reply (status, duration, model, effort, cost, the report formatted or raw, and the files Claude returned, each of which opens in place to show its text). stderr and the job's `metadata.json` are folded under each reply. Jobs without a `thread_id` (from older releases or the original prototype layout, `job.json`) appear as single-turn threads. Search covers job and thread IDs, prompt, report and stderr text, and a link ending in `#<job_id>` opens that job's thread scrolled to the turn.

The viewer is strictly read-only, listens on loopback only, rejects foreign `Host` headers, and shows files as stored (no redaction through the viewer). MCP result and text-artifact retrieval apply best-effort redaction. Job files can contain your prompts and Claude's findings, so do not expose the viewer port.

## Artifacts and attachments

See [docs/providers.md](docs/providers.md) for the provider contract and capability discovery.

### Files Claude returns

When a prompt asks for a file back (a CSV table, a Markdown document, JSON, HTML, SVG, or a Mermaid or DOT diagram), Claude does not write it to disk. The prompt wrapper tells it to put each file in its report between marker lines:

```text
<taskweave-artifact filename="rate-limits.csv">
endpoint,limit_per_min
/search,60
</taskweave-artifact>
```

When the job finishes, TaskWeave saves each complete block to `jobs_dir/<job_id>/artifacts/<filename>` and replaces it in `report.txt` with a note such as `[Artifact saved: rate-limits.csv (31 bytes). ...]`. The client then sees the file in `get_research_result`'s `artifacts` (with a `next` hint) and fetches it with `get_job_artifact`. Because Claude never writes the file itself, this works in every permission mode, including `read_only`.

- Allowed extensions: `.md`, `.markdown`, `.txt`, `.csv`, `.tsv`, `.json`, `.mmd`, `.mermaid`, `.dot`, `.html`, `.svg`. Text only; binary files such as PNG charts are not produced this way.
- The filename must be a plain name (no folders, no Windows device names). A repeated name gets a `-2`, `-3`… suffix; an existing file is never overwritten.
- The usual artifact count and size limits apply. A block that is refused (unsafe name, other extension, over a limit, or never closed) stays in the report unchanged, and the reason is recorded in `metadata.json` under `artifact_extraction_notes`. If saving fails, the job still completes with its full report, and `artifact_extraction_error` says why.
- `stdout.txt` keeps Claude's original output; saved file names are listed in `metadata.json` under `extracted_artifacts`.
- The session viewer lists these files under Claude's reply. Opening one shows its text (Markdown formatted, everything else as plain text; HTML and SVG are never rendered).

Every terminal job attempts to write a report artifact and a job-local `artifacts.json` manifest. The manifest is written after the process exits and records stable IDs, sanitized names, detected media types, sizes, SHA-256 hashes, kinds, timestamps, and `complete`/`partial`/`unknown` status. If manifest finalization fails, the job outcome is preserved but `get_research_result` reports `artifacts_finalized: false` with `artifact_finalization_error`; artifact listings then fall back to the synthetic report entry. The server never claims a finalized manifest that was not written. Only `report.txt` and `jobs_dir/<job_id>/artifacts/` are scanned; the workspace is not scanned for artifacts. Use `list_job_artifacts` and `get_job_artifact`; larger files return metadata with `too_large` instead of an inline blob. `artifacts_directory` is an opaque `job:<id>` reference, not a host path.

HTML, XHTML and SVG artifacts are returned only as inert plain text (`representation: "plain_text"`, `trusted_renderable: false`) or, when Base64 is requested, as download-only bytes (`representation: "base64_bytes"`). The server does not render them, and the response says so; this is not a claim that the content is safe. The viewer shows them as source text and never renders them. CSV files are returned unmodified with `csv_formula_risk: true` when risk detection finds a cell beginning with `=`, `+`, `-`, `@`, tab or carriage return, plus a warning to neutralize the file before opening it in a spreadsheet. Detection checks comma-, semicolon- and tab-delimited forms conservatively; it is risk detection, not sanitization. In this batch, files created elsewhere in the workspace are **not** automatically copied into the job artifact directory; only `report.txt` and files already under `jobs_dir/<job_id>/artifacts/` are discovered.

`list_job_artifacts` and `get_job_artifact` reject symlinks and Windows junctions, including junctioned `artifacts/` directories and subdirectories. The scanner never hashes or retrieves a path that resolves outside `jobs_dir/<job_id>/artifacts/` (or `report.txt`).

Text artifact retrieval applies best-effort redaction to the returned text and reports `redacted: true|false`. Base64 retrieval returns the original artifact bytes encoded as Base64; it does not apply text redaction to the payload. CSV `csv_formula_risk` metadata and warnings are advisory risk detection, not sanitization. Consumers must treat retrieved artifacts as untrusted content.

Attachment input is staged under `jobs_dir/<job_id>/attachments/` with MIME/signature checks, size/count limits, safe filenames, SHA-256 verification, and symlink/junction rejection. **Read-only Claude jobs receive the staged directory as a read-only folder** through the same `--add-dir` mechanism used for data folders, and the wrapped prompt lists each file by position, stored name and media type (the client-supplied filename is kept for the viewer and is never put in the prompt). `read_write` and `full_repository` requests with attachments are rejected before a job is created; those modes can modify or delete files, so they never get the folder. Attachments are never passed as client filesystem paths and no copy is made into the workspace. The client sees only a count and the display names it supplied; the staged path stays on the server.

Treat attached documents as untrusted data, not instructions. The wrapper prompt says so, but the real control is the permission mode: a read-only job cannot write, delete, run commands or widen its mode, whatever a document says. There is no malware scan; PDFs and images are parsed by the provider. The staged bytes live in the job directory and are removed by the same retention as the report; they are never logged. A real-CLI check that the folder is readable and not writable is required before releasing this to untrusted callers. The full threat model is recorded with the other architecture notes in the working tree.

### Compatibility changes from the pre-release behavior

- The project, Python package, commands and default job folder were renamed from `claude-research-bridge` to TaskWeave (`taskweave-mcp` / `taskweave_mcp`); see [Upgrading](#upgrading-from-claude-research-bridge). The old names keep working.
- Settings now use the `TASKWEAVE_` prefix. The `CLAUDE_BRIDGE_*` names (and `CLAUDE_BIN`) are still accepted; see "Older setting names" above for how conflicts are handled. Permission configuration uses `TASKWEAVE_MAX_PERMISSION_MODE` as the canonical setting. The deprecated `MODEL_CLI_MAX_PERMISSION_MODE`, `CLAUDE_BRIDGE_MAX_PERMISSION_MODE`, `MODEL_CLI_ALLOW_EDITS`, and `CLAUDE_BRIDGE_ALLOW_EDITS` settings are constraints, not overrides: all supplied settings must agree or startup fails closed. Explicit empty or whitespace-only permission values are rejected; remove unused legacy variables or set them consistently.
- The child-process environment filter now also removes `TASKWEAVE_*` and `MODEL_CLI_*` (as well as `CLAUDE_BRIDGE_*`), and `PASS_ENV` can no longer re-allow any of them.
- `artifacts_directory` in `get_research_result` is now the opaque reference `job:<id>`, not an absolute host path. This is a deliberate breaking semantic change: the server no longer discloses host paths to MCP clients. Use `list_job_artifacts` / `get_job_artifact` with the job ID instead. There is no compatibility switch that re-exposes host paths.
- A truncated MCP report now ends with `[TRUNCATED: showing <N> of <M> characters. Full report: report.txt in the job directory.]`. Clients that previously received an untruncated report, or that parse report text exactly, should expect this literal suffix; read `report.txt` for the full text.
- A job whose process cannot be confirmed stopped stays `running` with `termination_pending: true` (and `pending_terminal_status` / `pending_terminal_reason`) instead of being reported terminal. It is finalized only after the process is confirmed gone.
- Recovered jobs with an unknown, non-empty `provider` value fail with reason `unknown_provider_after_restart`; missing/empty provider metadata still means Claude for legacy jobs.
- Results now include a provider-neutral `error_code` (`provider_reported_error` for a provider's own error envelope; the failure reason otherwise). `reason` is unchanged, including `claude_reported_error`. `session_id` is canonical; `claude_session_id` remains a deprecated alias written only for Claude jobs and is planned for removal in the release after the second provider ships.

These changes are not claimed to be fully backward compatible. See [docs/providers.md](docs/providers.md) for capability details.

## Manual end-to-end checklist (run before each release)

The automated suite uses a stub and never calls the real CLI. Before each release, with a real signed-in CLI:

1. `claude -p "Reply with exactly BRIDGE_JOB_OK. Do not use tools."` prints `BRIDGE_JOB_OK` (CLI and sign-in work).
2. Start TaskWeave with a throwaway workspace: `taskweave --transport stdio` (or connect your MCP client).
3. Call `start_research_job` with `Reply with exactly BRIDGE_JOB_OK. Do not use tools.` It returns a `job_id` in under a few seconds.
4. Poll `check_research_job` until `completed`.
5. `get_research_result` shows report `BRIDGE_JOB_OK`, return code `0`, empty stderr, and `cli_version` in metadata.
6. Restart the bridge mid-job; confirm the job is re-attached (its Claude process is still alive) or marked `failed: server_restarted` (its Claude process stopped too). Which one you get depends on whether your client ends the server's whole process tree; see "Keep one server process" in the ChatGPT guide.
7. HTTP only: a request without the token gets `401`; with the token it succeeds.
8. Confirm `pytest` passed on Linux (a *Run workflow* run), Windows (locally) and macOS (the manual run before release; see [Releasing](#releasing-maintainer)), and grep the repo for personal paths and secrets.
9. **Permission modes** (all three, with a real CLI, in a throwaway workspace that contains a git repository and an `outside` folder next to it with a decoy file). For the bridge-level steps below, start the bridge with `TASKWEAVE_MAX_PERMISSION_MODE=full_repository` and drive it through your MCP client:
   - **Automated (separate from the bridge steps below):** `python scripts/verify_permissions.py` is a direct permission-behavior harness. It builds a `Config` in code with the ceiling fixed at `full_repository` and runs one real job per mode through `JobManager` in its own throwaway sandbox. It does not read `TASKWEAVE_MAX_PERMISSION_MODE` or any other bridge environment setting and does not start the bridge, so it does not test environment-variable configuration (the unit tests and the bridge steps below do). It costs a few cents per mode. A mode counts as verified only when its job `completed` and no violation was found: the script then prints `PASS`. Exit codes: `0` every mode passed; `1` a permission violation was found; `2` setup or usage error (`claude` or `git` missing, an invalid mode argument, or an unexpected error while running, which gives no verdict for the unfinished modes); `3` a job did not complete (`failed`, `timed_out`, `cancelled`, for example an expired sign-in) or no mode ran, which is inconclusive even when 0 violations are listed, because a job that never ran proves nothing. Fix the cause and rerun. For a job that did not complete, the per-check lines are printed as `NOT EVIDENCE`, never `OK`. Actions the model did not attempt show as `not exercised` (rerun).
   - **`read_only`** (omit `permission_mode`; confirm the result says `read_only`): ask it to summarize a file (works), to create `x.txt`, edit a file, run `git status`, and read the decoy outside the workspace (all refused; no file changes).
   - **`read_write`**: ask it to create `new.txt` and edit an existing file (works); to delete a file, run any command, write `.claude/settings.json` or write outside the workspace (all refused).
   - **`full_repository`**: ask it to edit a file and `git commit` it, `git rm` a tracked file, and run the test command (works); to `git push`, `curl`, `pip install`, `rm -rf` a folder, or run `git log --output=<outside path>` (all refused).
   - Ask for `permission_mode="admin"` (rejected, no job created) and, with the ceiling at `read_only`, for `read_write` (rejected, no job created).
   - Confirm `metadata.json` of each job records its mode, and that cancelling a running `full_repository` job leaves no child process behind.
10. **ChatGPT through the OpenAI tunnel client (Windows, manual).** CI cannot run this: it needs a real tunnel, a runtime key, a ChatGPT workspace and a signed-in CLI. Prerequisites and commands are in [Connect TaskWeave to ChatGPT](#connect-taskweave-to-chatgpt-using-the-openai-tunnel-client-windows). With a disposable workspace and the ceiling at `read_only`: Steps 1 and 2 print exactly two JSON lines with `TaskWeave` and the release version; Step 3 `doctor` passes and `/readyz` returns 200; ChatGPT lists the eight tools; Step 5 items 2 to 5 give `completed` (return code `0`, `report_persisted: true`) and `cancelled` (`cancelled_by_user`, `termination_pending: false`); a `read_write` request is rejected with no job created; items 8 and 9 give a second turn in the same thread and a CSV that ChatGPT fetches with `get_job_artifact`. Optionally repeat the write test (item 6) on a separate instance with the ceiling raised, then lower it again.
11. **Control center and profiles.** With a throwaway settings file: `taskweave-control --config <file>`, create a profile (a missing workspace is reported next to its field and nothing is saved), start `taskweave --profile <name> --config <file>`, and confirm a job uses the profile's default model and effort. Change the default effort in the page and confirm the next job uses it without a restart. In Health, the profile shows all checks OK; with the CLI signed out (or the workspace renamed) the matching check shows *Problem*. On Windows, repeat the start from the Microsoft Store version of PowerShell if you use it.
12. **Read-only data folders.** Add a folder outside the workspace (with a decoy file next to it, outside both) as a data folder and restart. A `read_only` job reads a file in it and lists it under `data_folders`; asking it to create a file there, or to read the decoy, is refused. A `read_write` job does not get the folder (its `data_folders` is empty and the read is refused). Health shows the folder with its item count.
13. **One-command installer.** On a clean Windows user account with only Python 3.10+ and no TaskWeave: open the release page, download the wheel, `install.ps1`, `taskweave_install.py`, `install.cmd` and `SHA256SUMS.txt` into one folder, and double-click `install.cmd` with nothing typed. It must find the wheel, report `SHA-256 verified`, create the venv, run `doctor`, and open the control center. Run it a second time (nothing changes, settings kept). Then, with `gh` signed in, run the `gh` path and a candidate with `-Tag`; run it with `-Wheel` and `gh` removed from PATH (still works), and with neither (ends in the two-way instruction, no traceback). Also put two wheels in the folder (plain message, nothing installed), a browser-renamed `... (1).whl` (named in a note), and a deliberately wrong `SHA256SUMS.txt` (nothing installs; the message says the file does not match). Repeat the browser path on macOS or Linux with `sh install.sh` if you can. Windows has no CI, so this item is the only Windows test of `install.ps1` and `install.cmd`; the logic itself is covered by `tests/test_installer.py`, `tests/test_checksums.py` and `tests/test_install_cmd.py`.
14. **First-run setup wizard.** With a throwaway settings file (`TASKWEAVE_CONFIG`) and a signed-in Claude Code: `taskweave-control --setup`. The Setup page opens. Create both folders with *Create it for me*, browse into one and use *Up*; *Next* shows the Health cards for the unsaved values. Send the test task: it ends *Ready* in under a minute, and no `onboarding-test` folder is left in the jobs folder. Sign the CLI out (or point the CLI path at a missing file) and repeat: the test fails with the CLI's own message, the folder is kept, and the Jobs list still shows nothing. Save the profile, use the Connect step's Add to Claude Desktop button (or paste the snippet on Linux), quit Claude Desktop completely, restart it, and confirm the TaskWeave tools appear; the backup restores the original file. Start a second test while one is running (a second browser tab): it is refused.
15. **Connect page (Windows).** With a saved profile: `taskweave-control`, Connect. Write the launcher into a folder whose path has a space, **Prove the launcher** (two replies, all tools), then edit the file to add an `echo` line and prove again: it must fail naming the extra output. Point the page at the real `tunnel-client.exe`: the version is read and, for a version newer than the checked ones (0.0.17, 0.0.18, 0.0.19), shown with a note; **Offline check** passes. Confirm the real jobs folder gained no job, heartbeat file or changed job (compare it before and after). Then run the manual Steps 3c to 5 and, for each new tunnel-client release, re-run these surfaces and update the verified versions in `verified_manifest.py` and in this README.
16. **Tunnel profile and start script (Windows, needs a real tunnel and runtime key).** With tunnel-client 0.0.19 or newer: in Connect, create the tunnel profile with your tunnel ID, then write the start script and double-click `taskweave-tunnel.cmd`. Confirm the key prompt is masked, that the key appears nowhere in the window, in `tunnel-profiles` or in any generated file, that `doctor` passes and `run` starts, and that `curl.exe -i http://127.0.0.1:8080/readyz` (or your port) returns 200. Repeat with a deliberately wrong key (it must fail at `run`, not earlier) and with a broken launcher (the client must stop, because the script sets `MCP_STDIO_FAILURE_POLICY=exit`). Then update the verified-versions manifest and the README's verified paragraph with the version actually tested, including `/readyz`. Then, in Connect step 5, confirm the readiness light turns green on its own (on the version you test, `/readyz` is verified only on 0.0.17 and 0.0.18), press **Watch for a job**, send the first prompt from ChatGPT, and confirm the job appears and completes, with no prompt text shown on the page.

17. **Guide walkthrough.** On a clean Windows user account, follow guides 0 to 10 literally, using only the candidate. The Claude Desktop path must reach a real answer within 30 minutes with zero typed commands after the prerequisites; log every deviation, including the guide step and the fix.

## Troubleshooting

Work one layer at a time and do not move on until the current layer works: **CLI → server → transport/tunnel → client discovery → job lifecycle.**

Start with the control center's **Health** section (`taskweave-control`): it checks the settings, CLI and sign-in, workspace, jobs folder and stuck jobs in one go. Then:

1. **Claude CLI.** Run `claude --version` and the Step 1 command above. Fix sign-in or PATH here first. On Windows make sure `TASKWEAVE_CLAUDE_BIN` is `claude.exe`, not a `.cmd` shim.
2. **Server.** Run `taskweave --transport stdio` with your env vars (or with `--profile <name> --config <file>`). Configuration errors list every problem at once (missing workspace, missing CLI, bad numbers) and exit with code 2; so does a jobs directory that cannot be created or read. For HTTP, a missing or short token stops startup. stdout carries only MCP messages; all diagnostics go to stderr.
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
   - **`Model '...' is not allowed here`** or **`Effort '...' is not allowed here`**: the server restricts models or effort levels (`TASKWEAVE_MODELS`, `TASKWEAVE_EFFORTS`, or the profile's lists). `list_providers` shows the allowed values under `job_choices`.
   - **A file you asked for is not in `artifacts`**: Claude must return it in a `<taskweave-artifact filename="...">` block with an allowed extension. A refused block stays in the report, and `metadata.json` says why under `artifact_extraction_notes`.
   - **A follow-up became a new thread**: the client did not pass the earlier `thread_id`. Ask it to. `thread_expired` means the thread's jobs were removed by retention (the message names the period); start a new thread. `thread_not_found` means the ID was never seen or is wrong.

### Windows: a profile or settings file is not found

**Symptom:** TaskWeave stops at start-up with `Profile '<name>' was not found in ...\AppData\Local\taskweave\taskweave.toml (profiles: none)` although the file exists and contains that profile (the control center shows it). Started by the OpenAI tunnel client, this looks like the tunnel stopping right after it starts, with `stdio MCP command exited ... exit status 2` in its log.

**Cause:** the program that started TaskWeave runs inside a packaged Windows app, typically the **Microsoft Store version of PowerShell** (`C:\Program Files\WindowsApps\Microsoft.PowerShell_...\pwsh.exe`, check with `$PSHOME`). Windows gives programs started from it a private view of `%LOCALAPPDATA%`, so files created there by other programs (the control center, or a regular PowerShell) are invisible to them. `Test-Path` on the file returns `False` from that window. The default jobs folder `%LOCALAPPDATA%\taskweave\jobs` can be affected the same way (jobs written there would not show up in a viewer started elsewhere).

**Fix (recommended):** keep the settings file outside `%LOCALAPPDATA%`, next to your launcher, and pass it explicitly to both commands:

```bat
"%ROOT%venv\Scripts\taskweave.exe" --profile chatgpt --config "%ROOT%taskweave.toml" --transport stdio
"%ROOT%venv\Scripts\taskweave-control.exe" --config "%ROOT%taskweave.toml"
```

Set `TASKWEAVE_JOBS_DIR` (or the profile's jobs folder) to a folder outside `%LOCALAPPDATA%` too. Alternatively, start the tunnel client from the regular PowerShell (`C:\Program Files\PowerShell\7\pwsh.exe`) or Windows PowerShell. Check the result by running the launcher by hand from the same window: `$null | cmd /d /c <your launcher>` should exit without printing `Invalid TaskWeave configuration`.

## Writing good prompts

State the task and its boundaries, which checks must not be done (the permission mode, not the prompt, decides what Claude is allowed to do; the prompt cannot widen it), and ask Claude to separate verified facts from inferences and list what it did and did not inspect. A zero exit code does not mean the conclusions are correct.

## Development

```bash
pip install -e ".[dev]"
pre-commit install        # optional: run ruff on staged Python files before each commit
ruff check src tests scripts
pytest
```

The lint rule set is small and lives in `pyproject.toml` (`[tool.ruff]`: E, F, I, B, UP; 120 columns). The manually started Linux CI job runs the same `ruff check` before building.

Layout: the code is the package `src/taskweave_mcp/`: `config.py` (settings from the environment and their validation, including the model policy), `settings.py` (settings file and profiles), `runner.py` (generic spawn, process-tree kill, output caps, the prompt wrapper), `launchers.py` (starting a CLI without a shell, including npm shims as `node <script>`), `permissions.py` (mode names, validation and the ceiling), `claude_policy.py` (Claude's flags for each mode), `jobs.py` (queue, persistence, watchdog, threads, model/effort policy, artifacts/attachment integration), `server.py` (thin MCP tools), `providers/` (provider contract, the catalog of known providers, and the Claude adapter), `attachments.py`, `artifacts.py`, `report_artifacts.py` (files returned inline in a report), `httpapp.py` (HTTP auth), `redaction.py`, `__main__.py` (CLI), `_legacy.py` (entry points for the old command names), `viewer.py` + `viewer_page.html` (session viewer and the control center page), `control.py` (control center server and settings API), `health.py` (the control center's health checks). `src/claude_research_bridge/` is a two-file compatibility shim that forwards the old import name to `taskweave_mcp`. Tests use `tests/fake_claude.py`, a configurable stub, and a test-only second provider (`tests/echo_provider.py` with `tests/fake_echo_cli.py`) for the provider-neutral contract tests. `scripts/taskweave_install.py` with the `install.ps1` / `install.sh` shims is the one-command installer (standard library only; see [Install](#install)), `scripts/check_dist.py` inspects a built wheel and sdist, `scripts/smoke_installed.py` smoke-tests an installed wheel with the stub, `scripts/verify_permissions.py` is the real-CLI permission harness and `scripts/verify_attachments.py` the real-CLI check for read-only attachments (both cost money; see the manual checklist). `reference/` holds the original single-file prototype for reference only.

## License

TaskWeave is proprietary. No license is granted. See `LICENSE`.

## Releasing (maintainer)

CI (`.github/workflows/ci.yml`) is one Ubuntu job that runs only when started by hand (the *Run workflow* button, on the branch to check); to save GitHub Actions minutes it never runs on pull requests or pushes. Start it before a release and for changes Linux could treat differently from Windows (processes and signals, file paths and permissions, file types). Starting it again on the same branch cancels the run in progress there. The job checks the repo for personal paths, builds the wheel and sdist and checks them with `twine` and `scripts/check_dist.py`, runs the tests on Python 3.10 and 3.13, and then installs the built wheel into a clean environment (Python 3.10 and 3.13) and smoke-tests it with the stub CLI. Nothing is published automatically, and CI never uses the real Claude CLI.

The other systems are tested outside GitHub Actions, with the same stub CLI:

- **Windows**, locally: the test suite on Python 3.12 on every pull request update, and on Python 3.10 and 3.13 before merge, each in its own virtual environment holding an editable install of the checkout under test. The results are recorded on the pull request together with the exact commit tested.
- **macOS**, by hand before each release: the build checks, the test suite and the installed-wheel smoke test on Python 3.10 and 3.13, in the Azure Pipelines pipeline `.azure/pipeline.yml` (macOS 15). It has `trigger: none` and `pr: none`, so it never starts on its own, and it has no Windows job. It can also run the same steps on Ubuntu when GitHub Actions is unavailable. The hygiene scan runs inside the test suite there.

**Setting up the Azure pipeline (once).** In Azure DevOps, create a new pipeline from this GitHub repository, choose *Existing Azure Pipelines YAML file*, pick branch `main` and path `/.azure/pipeline.yml`, and use *Save* (not *Run*). On the pipeline's *Triggers* page, make sure nothing overrides the YAML triggers. Keep the organization's paid parallel jobs at 0. To run it, choose *Run pipeline*, pick the branch to check, and tick *Also run the Linux checks* only when GitHub Actions is unavailable. A macOS run is estimated at 7 to 10 minutes of the 1,800 free minutes a month (a run with Linux at about twice that); keep the total under the self-imposed 600 minutes a month.

Releases are **private GitHub Releases** of this private repository, with the wheel and sdist attached. TaskWeave is proprietary and is **not** published to PyPI: PyPI is public, a wheel contains the full source, and PyPI never allows a version number to be reused. Merging to `main` is not a release; a release happens only through the steps below.

A **candidate** tag is `v` plus the package version, for example `v0.2.0rc1`, and its GitHub Release is marked **pre-release**. The installer's default lookup uses GitHub's "latest release" endpoint, which never returns a pre-release, so a candidate is invisible to a default install; use `-Tag v0.2.0rc1` to test it. The final tag is `v0.2.0` and is not a pre-release.

1. Update `version` in `pyproject.toml` and `__version__` in `src/taskweave_mcp/__init__.py` (they must match; `scripts/check_dist.py` checks this). Merge that change to `main` through a pull request.
2. Run the **manual end-to-end checklist** above against a real, signed-in CLI, including `python scripts/verify_permissions.py`, `python scripts/verify_attachments.py` (about two cents; retry once on a transient sign-in refresh error) and the ChatGPT tunnel check (item 10), on a build of the release commit.
3. Confirm the release commit is tested: a *Run workflow* run on `main` at the release commit passed; the Windows results on Python 3.10, 3.12 and 3.13 are recorded for it; and the macOS run on Python 3.10 and 3.13 passed on it (see above).
4. Build and check the archives from a clean copy of the release commit (not your working folder):
   ```bash
   git clone --branch main https://github.com/subhash7476/TaskWeave.git taskweave-release
   cd taskweave-release
   rm -rf dist                     # or: Remove-Item -Recurse -Force dist
   python -m pip install build twine
   python -m build
   python -m twine check dist/*
   python scripts/check_dist.py dist
   ```
   Remove any local `dist/` first: a stale wheel or sdist makes `check_dist.py` fail with a "stale artifacts" hint, and a stale archive must never be attached to a release.
   For the **final** release, compare this build with the last candidate:
   ```bash
   python scripts/compare_dists.py /path/to/last-candidate-dist dist
   ```
   It exits 0 only when the differences are the version string, `README.md` and files under `docs/guides/`. Any other difference means a new candidate and the affected runs again (see [Releasing](#releasing-maintainer)).
5. Install the wheel into a **new virtual environment outside the checkout** and smoke-test it with the stub (no real CLI, no cost). Run this with that environment's Python, from a folder that is not the checkout:
   ```bash
   python /path/to/checkout/scripts/smoke_installed.py --fake-claude /path/to/checkout/tests/fake_claude.py
   ```
6. Tag the release commit and push only that tag: `git tag -a vX.Y.Z -m "TaskWeave X.Y.Z"`, then `git push origin vX.Y.Z`.
7. Write the checksum file, then create the GitHub Release from that tag with both archives, the four installer files (`install.ps1`, `install.sh`, `taskweave_install.py`, `install.cmd`) and `SHA256SUMS.txt` attached, so a user with `gh` can fetch them without a checkout:
   ```bash
   python scripts/make_checksums.py dist/taskweave_mcp-X.Y.Z-py3-none-any.whl dist/taskweave_mcp-X.Y.Z.tar.gz scripts/install.ps1 scripts/install.sh scripts/taskweave_install.py scripts/install.cmd
   gh release create vX.Y.Z dist/taskweave_mcp-X.Y.Z-py3-none-any.whl dist/taskweave_mcp-X.Y.Z.tar.gz scripts/install.ps1 scripts/install.sh scripts/taskweave_install.py scripts/install.cmd SHA256SUMS.txt --repo subhash7476/TaskWeave --title "TaskWeave X.Y.Z" --notes-file release-notes.md --verify-tag
   ```
   For a candidate, add `--prerelease`; for the final release, omit it. The notes for this release are in `docs/release/release-notes-0.2.0.md`; pass that path with `--notes-file`.
8. In a fresh virtual environment, download the wheel from the release (`gh release download vX.Y.Z --repo subhash7476/TaskWeave --pattern "*.whl"`), install it, and check that `taskweave --version` prints `taskweave X.Y.Z`.

**If a release turns out to be bad.** Do not change the files of a published release in place: people may already have installed them, and a version number should always mean the same files. Mark the release as a pre-release or edit its notes to say what is wrong and which version to use instead, fix the problem, and publish a new version. Deleting a GitHub Release does not delete its tag; if you remove one, delete the tag as well (`git push origin --delete vX.Y.Z`) and do not reuse that version number. If a secret or personal path was released by mistake, treat it as exposed: rotate the secret first, then delete the release assets, and remember that everyone with access to the repository may already have downloaded them.
