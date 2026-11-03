# CLAUDE.md: claude-research-bridge

> **Status note.** This file is the original build brief that guided the implementation. The code has since moved on in a few places; where this file and the code differ, `README.md` and `docs/permission-modes.md` are authoritative. Main differences: `CLAUDE_BRIDGE_ALLOW_EDITS` was replaced by three per-job permission modes (`read_only`, `read_write`, `full_repository`) with an operator ceiling `CLAUDE_BRIDGE_MAX_PERMISSION_MODE`; there are eight
tools (including `cancel_research_job`, `list_research_jobs`, `list_job_artifacts`,
`get_job_artifact`, and `list_providers`); and CLI 2.1.286 now accepts `--tools ""`. The product name is TaskWeave; the package, module and settings are now `taskweave-mcp` / `taskweave_mcp` / `TASKWEAVE_*` (the old `claude-research-bridge` names remain as deprecated aliases). TaskWeave is proprietary and free to use under `EULA.md` (a draft until a lawyer reviews it). Each version is released twice: as a **private GitHub Release** of this repository with every file, and as a **public release** in the releases-only repository `subhash7476/taskweave-releases`, which the installer downloads from over HTTPS (no account, invite or `gh`). Never to PyPI; the `uvx` / `pip install` / "document the PyPI publish steps" goals below are superseded by the README's Install section and `docs/maintainers/releasing.md`. CI is no longer a three-system GitHub Actions matrix; the Testing section below says where each system is tested now.

## Current modules (`src/taskweave_mcp/`)

The layout in "Tech constraints" below is the original plan. What exists now, for orientation (behaviour is described in `README.md` and `docs/`):

- `__main__.py`: CLI entry (`taskweave`, `taskweave-mcp`), transport selection, and the `taskweave doctor` self-check (exit 0/1/2, `--json`).
- `server.py` (thin MCP tools), `httpapp.py` (HTTP transport and bearer-token auth), `config.py`, `settings.py` (profiles file), `health.py`.
- `jobs.py`: `JobManager` with the queue, watchdog `tick()`, persistence and the public API. Its other parts are mixins in their own files (methods unchanged, still `JobManager` methods): `job_recovery.py` (restart recovery), `job_threads.py` (turns, expired-thread hints, carry-over), `job_policy.py` (provider, model, effort, cost cap, mode and folder choices) and `job_process.py` (launch, supervision, output limits, termination, the finish). `job_common.py` holds the job states, `ERROR_CODES`, `JobError` and helpers; `jobs` re-exports them, so existing imports work. A test that patches a helper must patch it in the module that calls it (for example `job_process._write_text_atomic` for the report write). Its lock is partitioned: a short state lock plus the `_starting`, `_terminating` and `_finishing` reservations, with kill and finish work done outside the lock. `_terminate` must not signal a pid it cannot verify (job finishing, process already exited, or a re-attached pid that fails the create-time check). `get_result` metadata goes through `_public_metadata`, which never exposes host paths (data folders appear by name only). Errors are `JobError(message, code)` with the closed `ERROR_CODES` set.
- `runner.py` (spawn and process-tree termination), `permissions.py` and `claude_policy.py` (permission modes and the server ceiling), `launchers.py`, `pathing.py`, `redaction.py`. `launchers.py` never runs a `.cmd`: it reads the program on the shim's `%*` line and runs a native `.exe` inside the shim's folder tree directly (it must start with `MZ`; npm's text placeholder for a skipped install script is refused with that reason), which is how an npm-installed Claude Code (`claude.cmd` starting `node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe`) works; `node <script>` only for providers with `node_entry`.
- `fsutil.py`: the one atomic writer (`write_text_atomic`, `replace`). On Windows a reader holding the destination open (the viewer, the control center, a test polling `metadata.json`) makes `os.replace` fail with `PermissionError`; `replace` retries that for about a second. Every atomic write (`metadata.json`, `report.txt`, artifact and attachment manifests, cancel requests, the settings file) goes through it; tests that simulate a failing replace patch `fsutil.os.replace`. The Claude Desktop writer keeps its own replace on purpose: there a locked file means Claude Desktop is running.
- `attachments.py`: client-supplied files for `read_only` jobs only (type allowlist, signature checks, count and size caps, listed in the prompt as `attachment N: <stored name> (<media type>)`). Threat model: `docs/architecture/attachments-threat-model.md`.
- `artifacts.py` and `report_artifacts.py`: text artifacts from `<taskweave-artifact>` blocks; the workspace is never scanned.
- `viewer.py`, `viewer_page.html` and `control.py`: the loopback viewer and the control center (`taskweave-viewer`, `taskweave-control`; token, origin and host guards). The page is `viewer_page.html` (markup and styles) plus `viewer_page.js` (the whole script, served at `/page.js`); the server passes the mode and, in the control center, the per-run token in a JSON data block (`id="taskweave-boot"`), so the CSP allows scripts from the server only (`script-src 'self'`, no inline script). A syntax error in the script blanks the page, and `tests/test_viewer_page_script.py` guards that (and that the HTML keeps no executable inline script).
- `cancel_requests.py`: cancelling from the control center. The control center never builds a `JobManager`; it writes a `cancel.request` file into the job folder and the running server honours it on its next `tick()`. A `server.json` heartbeat (written every 5 s, stale after 15 s) tells the page whether a server is running.
- `stream_output.py`: opt-in streamed output (`TASKWEAVE_STREAM_OUTPUT`, default off). Finds the final `result` event of a `stream-json` stdout.txt and builds the live tail and the viewer's safe view. The stream's first event holds host paths and the user name, and user events hold tool results, so only assistant text and tool *names* may leave the job folder; a parser fallback for a killed stream must never return raw events. The same rules cover the JSON *array* of events that CLI 2.1.317 prints for `--output-format json` with `--restricted` (`is_stream`, `events`, `find_result` and `safe_view` accept both shapes; `find_result` also finds the last element in the end of a big array read without its start). Served by `GET /api/jobs/{id}/live` in `control.py`.
- `control_process.py`: `taskweave-control --background` (open the running control center, or start one with no window and wait until it answers) and `--stop`. A running control center records `control-center.json` (pid, port) next to its settings file and removes it on exit; `--stop` signals only a process whose command line is the control center, so a stale record is removed, never acted on. The installer's shortcuts run these.
- `diagnostics.py`: the support report (`taskweave doctor --support`, Health's **Copy diagnostics** via `GET /api/health?support=1`): the health report plus versions as text, scrubbed of secret values (`redaction`), e-mail addresses and tunnel IDs (first, since a user name is often part of an address), then the home folder (`~`) and the user name as a whole word. Never prompts, reports or file contents.
- `budget.py`: daily and monthly budgets across all jobs (`TASKWEAVE_DAILY_BUDGET_USD`, `TASKWEAVE_MONTHLY_BUDGET_USD`, local calendar). A finished job's cost (`ProviderOutput.cost_usd`, Claude's `total_cost_usd`) is saved as `cost_usd` in its metadata and appended to `spend.jsonl` in the jobs folder, which retention never removes. `submit` refuses with `budget_exceeded` while a budget is used up, and a queued job that would start then fails with that reason; the first-run test task (`tool_free`) is exempt. A running job is never stopped; the per-job cap bounds overshoot. Health shows spending.
- `notify.py`: opt-in desktop notification (`TASKWEAVE_DESKTOP_NOTIFY`) carrying only the job id and status.
- `_legacy.py`: the deprecated `claude-research-bridge` command names.
- `maintenance.py`: `taskweave uninstall` and `taskweave update`. Update asks the public releases API (`urllib`, no credentials) for the latest release (or `--tag`), downloads that release's `taskweave_install.py` (checked against GitHub's digest) over the kept copy, and hands over with `--tag`, `--no-open` and the recorded workspace and profile. `cached_check` backs the control center's `GET /api/update` notice: at most one request a day (`update-check.json` next to the settings file), off with `TASKWEAVE_UPDATE_CHECK=false`, errors reported, never raised; the MCP server never checks. The installer keeps a copy of itself in `<root>/installer` and records in `install.json` what it did (venv, base Python, settings, PATH entries, links, start-up line, shortcuts, the Windows Apps listing, a bootstrapped Python). These commands hand over to that copy with the base Python (Windows: a new console, then exit; POSIX: `execv`), because Windows cannot replace or delete a running program's files. The installer's `--uninstall` removes only what the record lists, never a command it did not create, keeps settings and jobs unless `--remove-data`, never removes the workspace, and asks first unless `--yes`.
- `onboarding.py`: the first-run wizard's backend. `run_test` (the `taskweave run-test` subcommand) runs one tool-free, read-only, cost-capped test job in its own process with a `JobManager` of its own in `<jobs>/onboarding-test` (not a job folder, so the viewer, retention and recovery ignore it); `TestRunner` spawns that subcommand for the control center, one at a time, with a hard wall-clock limit, and relays a rebuilt, redacted, capped result. The control center never builds a `JobManager`: `onboarding` imports `jobs` only inside `run_test`. `list_folders`/`create_folder` back the folder picker. Tool-free is `JobRequest.tool_free` → `claude_policy.policy_for(..., tool_free=True)` (`--tools ""`, no allow list), accepted only for `read_only` and only by providers whose capabilities say `tool_free`; only the wizard sets it, never an MCP tool. Routes are `/api/onboarding/*` in `control.py` (token and origin like other writes). Design: `docs/architecture/onboarding-plan.md`.
- `claude_desktop.py`: finds Claude Desktop's config (Windows `%APPDATA%` and the Store package tree, macOS Application Support; Linux none), builds the entry from the saved profile, previews the change without returning file contents, and writes it with a byte-exact backup and an atomic replace. A change after preview is 409; a locked file is 409 with the quit-Claude-Desktop message. Preview and apply accept only a path in `candidate_paths` (`allowed_path`): a pasted path must name one of Claude Desktop's own locations, never just any file with that name. Routes are `/api/claude-desktop*` in `control.py` (token, origin, Host and JSON guards).
- `tunnel_setup.py`, `tunnel_checks.py`, `verified_manifest.py`, `tool_names.py` (Connect page, Windows): pure generators (launcher text, tunnel command with forward slashes, tunnel IDs, version-keyed hints, launcher writer) the tunnel profile and start-script generators (`init_args`, `scan_profile`, `start_script_text`, `write_files`), and process checks (prove a launcher, find and version-check the tunnel client, `tunnel-client dev proxy`, `ensure_profile`). The start script asks for the runtime key in the user's own window and takes the variable name from the generated profile's `api_key` line, never a default; no function or route accepts a key. The profile lives in `tunnel-profiles` next to the launcher and every tunnel-client call passes `--profile-dir` (0.0.19 moved its default folder; creating the profile needs 0.0.19 or newer). The stub (`tests/fake_tunnel_client.py`) exits 3 when `--profile-dir` is missing so a test can never write into the real home folder. A non-ASCII path (a user name like "José" is in the default install folder) is written as its 8.3 short name (`tunnel_setup.ascii_path`, `GetShortPathNameW`); without one it is refused with the `-Root C:\TaskWeave` advice. Rules: never a shell; child environments drop keys, tokens and `CONTROL_PLANE*`; loopback requests ignore proxies and redirects; results are rebuilt, redacted and capped; the runtime key is never accepted. `verified_manifest.py` is the single list of tunnel-client versions and surfaces the code was checked against (floor 0.0.17); `tests/test_tunnel_setup.py` keeps it, `tests/fake_tunnel_client.py` and the README in step. `taskweave --setup-check` (stdio only) serves over a temporary jobs folder so proofs never touch real job state. `tool_names.TOOL_NAMES` must match the registered tools (a test checks). Routes are `/api/connect/*` in `control.py`. Readiness and the first-job watcher (`tunnel_checks.readiness`, `jobs_since`; routes `/api/connect/ready` and `/api/connect/first-job`): readiness is advisory and loopback only (`loopback_request`, no proxy, no redirects); the watcher is read-only, rebuilds each row from three metadata fields and never opens a prompt, report or artifact; `since` is validated server-side (ISO time with a time part, not in the future); the watched folder is the variables launcher's `TASKWEAVE_JOBS_DIR` line, or the saved profile's for a profile launcher, and a mismatch is refused. Job metadata records no origin, so a job proves only that something submitted one. Design: `docs/architecture/tunnel-step-plan.md` and `docs/architecture/tunnel-pr-b-plan.md`.
- `scripts/taskweave_install.py` (not part of the package): the one-command installer. Standard library only, because it runs before TaskWeave is installed and must never import `taskweave_mcp`. It asks once for the EULA (`--accept-eula` for scripts; the accepted version is kept in `install.json` in the install root, written only after the folders are created), takes `--wheel`, uses the one TaskWeave wheel next to it, or downloads the latest release from the public releases repository over HTTPS with `urllib` (each file checked against GitHub's SHA-256 digest; `--gh` keeps the old GitHub CLI download for a private repository), creates the venv, installs, puts the three commands on PATH (Windows: copies of the launchers in `<root>/bin` added to the user PATH in the registry; macOS and Linux: links in `~/.local/bin` plus one marked line in the shell's start-up file when needed; `--no-path` skips it, and the tests always pass it), writes a starter profile (never over an existing settings file), runs `taskweave doctor` and opens the control center. `install.ps1` and `install.sh` are thin shims that find Python 3.10+ and call it; with none, they download Astral's uv from PyPI (version and per-system SHA-256 pinned in `UV_WHEELS` in the module, which `tests/test_uv_bootstrap.py` keeps equal to both shims), check it, and let it install a private Python 3.12 into `<root>/python` (`--no-bin --no-registry`, `UV_NO_CONFIG`), then pass `--bootstrapped-uv` / `--bootstrapped-python-dir` so `install.json` records it for uninstall; `install.cmd` is the double-click wrapper for Windows, using `-ExecutionPolicy Bypass` because a browser download carries the mark that the default policy refuses. All logic and tests live in the module (`tests/test_installer.py`, `tests/test_install_cmd.py`). Releases attach all four files plus `constraints.txt`, `EULA.md` and `SHA256SUMS.txt` (`scripts/release_assets.py`). `scripts/prepare_public_repo.py` writes the public repository's pages (landing page `docs/public/README.md`, the EULA, the guides, the README as `docs/reference.md`, the user docs) with every link rewritten and checked; it never copies maintainer pages or code. `scripts/make_wheelhouse.py` downloads one system's dependency wheels for Python 3.10 to 3.13 (resolved per system with `uv pip compile --python-platform`, held to `constraints.txt`); the installer installs from a `wheelhouse` folder next to it with `--no-index` first and skips the pip upgrade then, falling back to PyPI only when the wheels do not fit. `scripts/make_bundle.py` zips one system's installer files, the wheel, `constraints.txt`, `EULA.md`, the wheelhouse and its own `SHA256SUMS.txt` into one folder `TaskWeave-X.Y.Z/` inside `TaskWeave-X.Y.Z-<system>.zip` (six systems, `release_assets.BUNDLE_SYSTEMS`, which must equal the uv pins and the wheelhouse systems). `scripts/make_mcpb.py` builds `TaskWeave-X.Y.Z.mcpb`, a Claude Desktop extension (MCPB `manifest_version` 0.4, server type `uv`): the package source, a `pyproject.toml` with the direct dependencies pinned and every `constraints.txt` line as `[tool.uv] constraint-dependencies`, and `src/server.py`, which copies the filled-in `user_config` values (`TASKWEAVE_MCPB_*`) to their `TASKWEAVE_*` names, skipping empty ones and unreplaced `${...}` placeholders, never overriding an explicit setting. `tests/test_mcpb.py` validates the manifest against a copy of the MCPB v0.4 JSON schema in `tests/fixtures/mcpb/` and serves the extracted bundle over stdio. `scripts/make_checksums.py` writes the release's `SHA256SUMS.txt`; the installer verifies a local wheel against it when the file sits next to the wheel. Design: `docs/architecture/onboarding-plan.md`.
- `packaging/docker/Dockerfile` (`docs/docker.md`): Node 22, Python, git, Claude Code at a pinned `CLAUDE_CODE_VERSION`, TaskWeave from the wheel with `constraints.txt`; user 10001, HTTP on 0.0.0.0:8080 (the token is required), read-only ceiling and spending limits by default, no baked secrets (`ANTHROPIC_API_KEY` and the token come with `-e`). `.dockerignore` sends only the wheel and `constraints.txt`. `tests/test_docker.py` checks these; the image is not built in CI.
- Design notes for the above live in `docs/architecture/`.

## What this project is

A standalone, distributable MCP server that lets any MCP client (ChatGPT via a tunnel, Claude Desktop, other agents) run long research tasks through a locally installed, already-authenticated Claude Code CLI, using a background job model.

It is a generalization of a working, machine-specific prototype. The prototype is in `reference/claude_research_job_server.py`. **Read it first.** It works; preserve its proven behavior (subprocess launch, stdin=DEVNULL, output capture, tool schema) and refactor from it rather than rewriting from scratch.

## Tools exposed (keep these names and semantics)

- `start_research_job(prompt)` -> returns `job_id` quickly (must never block on Claude finishing).
- `check_research_job(job_id)` -> status: queued | running | completed | failed | timed_out | cancelled.
- `get_research_result(job_id)` -> final report text, stderr, return code, metadata. Must work even after failure.

Optional additions once the core is solid: `cancel_research_job(job_id)`, `list_research_jobs()`.

## Why the job model exists

A single synchronous `ask_claude` call exceeded the tunnel's response deadline on long tasks. Every tool call must return in seconds. Never reintroduce a blocking call.

## Goals for this refactor

1. **No hardcoded machine paths.** Everything configurable via env vars (and optionally a config file), with sensible defaults:
   - `CLAUDE_BRIDGE_WORKSPACE`: the fixed working directory Claude runs in. **Required**, no default; fail fast with a clear message if unset or missing.
   - `CLAUDE_BIN`: path to the CLI. Default: `shutil.which("claude")`.
   - `CLAUDE_BRIDGE_JOBS_DIR`: default under the user's data dir (use `platformdirs`).
   - `CLAUDE_BRIDGE_MAX_CONCURRENT`: default 1.
   - `CLAUDE_BRIDGE_JOB_TIMEOUT_SECONDS`: default 1800.
   - `CLAUDE_BRIDGE_ALLOW_EDITS`: default false (see Security).
2. **Cross-platform.** Windows, macOS, Linux. Use `pathlib` everywhere, no shell string concatenation, and handle Windows process-tree termination properly (kill the child tree, not just the parent).
3. **Persistent job state.** Write `metadata.json` per job directory on every state change; reload on startup. A server restart must not orphan jobs. Jobs that were `running` at restart become `failed` with reason `server_restarted` (or are re-attached if the PID is still alive and verifiable).
4. **Real timeout watchdog.** A background task enforces the timeout independently of status polling. Terminate the process tree, mark `timed_out`, keep any partial output.
5. **Configurable concurrency** with a queue. Excess jobs wait as `queued` rather than being rejected, up to a configurable queue limit.
6. **Safe defaults.** See Security.
7. **Two transports:** stdio (local clients) and streamable HTTP (remote use), selectable via CLI flag, e.g. `claude-research-bridge --transport stdio|http --host 127.0.0.1 --port 8080`.
8. **Easy install:** `uvx claude-research-bridge` and `pip install claude-research-bridge` both work. Console-script entry point. No manual venv steps for the user.

## Tech constraints

- Python 3.10+. Use the MCP Python SDK pinned to the 1.x line (`mcp>=1.28,<2`). **MCP SDK 2.x broke the `FastMCP` import in the prototype environment; do not upgrade without verifying.**
- Layout:

```
claude-research-bridge/
├── pyproject.toml
├── README.md
├── CLAUDE.md
├── LICENSE
├── .gitignore
├── .env.example
├── reference/claude_research_job_server.py   # original prototype, read-only reference
├── src/claude_research_bridge/
│   ├── __init__.py
│   ├── __main__.py     # CLI entry, argument parsing, transport selection
│   ├── server.py       # FastMCP tool definitions only; thin
│   ├── jobs.py         # JobManager: queue, launch, persistence, watchdog
│   ├── runner.py       # builds the claude CLI command, spawns/terminates process trees
│   └── config.py       # env/config loading and validation
└── tests/
    ├── fake_claude.py  # stub CLI used by tests
    └── test_*.py
```

- Keep `server.py` thin; all logic lives in `jobs.py`, `runner.py`, `config.py` so it is unit-testable without MCP.
- Job IDs: random (uuid4 hex), never sequential or guessable.
- Validate `job_id` format before touching the filesystem (prevent path traversal).

## Claude CLI invocation notes (learned the hard way)

- Run non-interactively with `-p "<prompt>"` and a text/JSON output format; always pass `stdin=subprocess.DEVNULL` so it never waits for input.
- CLI 2.1.317: `--output-format json` with `--restricted` prints a JSON array of every event, not one result object. Take only the final `result` element (see `stream_output`).
- `--tools ""` **fails** (the CLI requires a value). To block all tools, `--disallowedTools "*"` worked.
- Verify current flag names against `claude --help` on the machine before relying on them; the CLI changes between versions. Detect and record the CLI version in job metadata.
- Output may not be visible until the process exits; do not promise incremental output. (With `TASKWEAVE_STREAM_OUTPUT=true` the CLI streams events and the control center can show a live tail; MCP clients still get the report only at the end.)

## Security (this matters once strangers run it)

- **Read-only by default.** Default to a restricted tool set that cannot edit files or run arbitrary commands. Editing or command execution requires explicit opt-in via `CLAUDE_BRIDGE_ALLOW_EDITS=true`, and the README must say so prominently.
- **CLI tool restrictions are not an OS sandbox.** State this plainly in the README. Recommend running in a container or a dedicated low-privilege user for untrusted use.
- **Fixed workspace.** Claude always runs with cwd = the configured workspace. The prompt cannot choose the workspace.
- **HTTP transport must be authenticated.** Require a bearer token (`CLAUDE_BRIDGE_AUTH_TOKEN`) when `--transport http` is used; refuse to start on a non-loopback host without one. Compare tokens in constant time.
- **Secrets.** Never log prompts or env vars that may contain keys. Redact the auth token and any `*_KEY` / `*_TOKEN` values in logs and error messages. Never write secrets into job metadata.
- Bound prompt size and result size returned through MCP (truncate with a clear marker and a pointer to the file on disk).
- Cap queue length and total jobs retained; add a cleanup policy for old job directories (configurable retention, default e.g. 14 days).

## Testing

- **Do not call the real Claude CLI in the automated suite.** It needs authentication and spends tokens. Use `tests/fake_claude.py`, a stub that can be configured (via env/args) to: print and exit 0; sleep past the timeout; exit nonzero with stderr; produce large output; spawn a grandchild process (to test tree-kill).
- Point `CLAUDE_BIN` at the stub in tests.
- Required test coverage: start/check/get happy path; failure path (get result still works); timeout enforced by the watchdog without polling; process-tree termination; concurrency limit and queueing; persistence across a simulated restart; invalid/path-traversal job IDs rejected; HTTP auth required and enforced; config validation errors are clear.
- **Where each system is tested** (`docs/maintainers/releasing.md`, "Releasing (maintainer)"):
  - **Linux, GitHub Actions, by hand.** `.github/workflows/ci.yml` is one Ubuntu job that runs only when started with *Run workflow*: the hygiene grep, the build with `twine check` and `scripts/check_dist.py`, `pytest` on Python 3.10 and 3.13, and the installed-wheel smoke test on both. It never runs on pull requests or pushes; it is started before releases and for changes Linux could treat differently from Windows. Do not add Windows or macOS runners, an OS matrix or automatic triggers; `tests/test_ci_workflow.py` guards this design.
  - **Windows, locally.** `pytest` on Python 3.12 on every pull request update, and on Python 3.10 and 3.13 before merge. Use one virtual environment per Python version holding an editable install of the checkout under test (check that `taskweave_mcp.__file__` points into that checkout); keep the extra environments outside the checkout, since only `.venv/` is ignored by git. Report the results on the pull request with the exact commit SHA tested, and say which versions ran and which are still pending.
  - **macOS, by hand before releases.** `.azure/pipeline.yml` (steps in `.azure/validate-steps.yml`): the build checks, `pytest` and the installed-wheel smoke test on Python 3.10 and 3.13, with `trigger: none` and `pr: none`, no Windows job and no paid parallel jobs. Its `includeLinux` parameter (off by default) runs the same steps on Ubuntu when GitHub Actions is unavailable. Do not copy the hygiene pattern into `.azure/` (the scan would find it there); the test suite runs the scan. `tests/test_azure_pipeline.py` guards this design.
  - Both clouds have small monthly free allowances: do not start extra cloud runs (*Run workflow*, re-runs, Azure) without the maintainer's go-ahead, and never claim a system was tested until its run actually passed.
- Add one **manual** end-to-end checklist (real CLI, tiny prompt: "Reply with exactly BRIDGE_JOB_OK. Do not use tools.") that the maintainer runs before each release. It lives in `docs/maintainers/releasing.md`.

## Task order (do these in sequence; commit after each)

1. **Orientation.** Read `reference/claude_research_job_server.py`. Write a short summary of its behavior and any bugs or fragile spots into `docs/prototype-notes.md`. Do not change behavior yet.
2. **Scaffold.** `pyproject.toml` (hatchling or setuptools, `src` layout, console script, pinned `mcp>=1.28,<2`), `.gitignore` (include `.env`, `jobs/`, `.venv/`), `.env.example`, LICENSE placeholder, empty package.
3. **Config.** Implement `config.py` with validation and clear errors. Unit tests.
4. **Runner.** Implement `runner.py`: command building, spawn, process-tree termination on every OS. Build `tests/fake_claude.py` alongside it. Unit tests.
5. **Job manager.** Implement `jobs.py`: queue, concurrency, per-job directory and `metadata.json`, reload on startup, timeout watchdog. Unit tests including simulated restart and timeout.
6. **MCP server.** Thin `server.py` exposing the three tools, then `__main__.py` with stdio. Test the MCP round-trip using the SDK's client against the stub.
7. **HTTP transport + auth.** Add streamable HTTP with bearer-token enforcement and the non-loopback guard. Tests.
8. **Safe-by-default tool restrictions.** Implement read-only default and the edit opt-in; test that the flags passed to the CLI differ by mode.
9. **Housekeeping.** Retention/cleanup, size caps, log redaction. Tests.
10. **Docs.** README with: what it is, install (`uvx`), config table, Claude Desktop config snippet, how to expose over a tunnel safely, the manual E2E checklist, security section, troubleshooting (adapt the one-layer-at-a-time approach: CLI -> server -> transport/tunnel -> client discovery -> job lifecycle).
11. **CI and release.** GitHub Actions test matrix; build wheel and sdist; document the PyPI publish steps. Do not publish; the maintainer does that.
12. **Optional.** `cancel_research_job`, `list_research_jobs`, MCPB desktop-extension manifest, Dockerfile (note the container needs the Claude CLI installed and authenticated).

## Out of scope

- The OpenAI tunnel client and its configuration. That is the user's own infrastructure, with their own tunnel ID and runtime key. The package must work without it (stdio, or HTTP behind any tunnel/reverse proxy). Document tunnel use as an example only.
- Shipping any credential, tunnel ID, key, or personal path. Grep the repo for `D:\`, `C:\Users`, real tunnel IDs (`tunnel_` followed by 32 lowercase letters or digits, optionally after a 4-character namespace: `tunnel_<ns>_<32>`) and OpenAI-style keys (`sk-proj-...`, `sk-svcacct-...`, `sk-admin-...`, or legacy `sk-` plus 40+ alphanumerics) before every commit (the CI hygiene check runs the same pattern); none may appear anywhere in the repository except in documents that quote these search patterns (this file, `docs/prototype-notes.md`) and the CI hygiene check. Setting names such as `tunnel_id` and `CONTROL_PLANE_API_KEY` may appear in setup docs, always with placeholders, never with real values. `reference/` was scrubbed of personal paths before the first publication.

## Working agreements

- **The Windows tunnel path is frozen** (2026-11-03, review item 2.6): the Connect page, `tunnel_setup.py`, `tunnel_checks.py` and `verified_manifest.py` get fixes and new tunnel-client versions only, no new features. Remote and cross-platform reach goes through OAuth on the HTTP transport (`docs/architecture/oauth-http-plan.md`).

- Small commits, one task at a time, tests green before moving on.
- If the prototype and this document disagree, stop and ask rather than guess.
- If a CLI flag or SDK API behaves differently than assumed here, verify against the installed version and note it in `docs/prototype-notes.md`.
- Never print or paste secrets in output, logs, or commit messages.
- When behaviour changes, update `README.md`, this file's "Current modules" list and the relevant `docs/` page in the same commit or pull request; do not leave the docs for later. The README is the user and operator reference (it is also the wheel's long description). The full ChatGPT walkthrough is `docs/chatgpt-tunnel.md`; the development setup, the manual checklist and the release steps are `docs/maintainers/releasing.md`. `tests/test_docs_text.py` checks that links and anchors between these pages resolve.

## Definition of done

`uvx claude-research-bridge --transport stdio` works in a fresh environment on Windows, macOS and Linux; the automated suite passes on all three (Linux in a manually started GitHub Actions run, Windows locally, macOS in the manual pre-release run); the manual E2E checklist passes against a real authenticated CLI; no personal paths or secrets exist in the repo; and the README lets a new user go from zero to a working tool call without help.
