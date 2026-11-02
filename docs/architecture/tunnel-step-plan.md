# Stage 3: connect to ChatGPT through the OpenAI tunnel client

Status: plan, not started. Stage 3 of [`onboarding-plan.md`](onboarding-plan.md); Stages 1 (installer, PR 22) and 2 (setup wizard, PR 23) are merged.

## 1. Problem

After Stage 2 a beginner has a saved, tested profile and a Claude Desktop snippet. Getting from there to ChatGPT is still the README's Steps 1 to 5 by hand: a launcher with the right quoting, a tunnel client download, a profile file, a key set in the right window, forward slashes in one place and backslashes everywhere else, `doctor`, `run`, `/readyz`, a connector in ChatGPT, then a test. Each step has a known trap (see the README's troubleshooting table), and most traps are about the machine, which TaskWeave can see and check.

The goal is not to automate the OpenAI side. It is to make the **machine side** boring and to make the **whole chain observable**, so a failure names its layer.

## 2. What can and cannot be done

| Piece | Who does it | How Stage 3 helps |
|---|---|---|
| Tunnel, tunnel ID, runtime key, roles, workspace association | The user, on the OpenAI Platform | Says exactly what to prepare and in which order, and that a new role can take up to 30 minutes. Cannot check any of it. |
| Launcher (`taskweave-stdio.cmd`) | TaskWeave | Generates it from the saved profile and proves it: the tunnel client's own command splitting, exactly two JSON lines on stdout. |
| Tunnel client download | The user | Shows what to download and verify. **Does not download or run anything unasked** (section 3, decision 4). |
| Tunnel profile (YAML) | The tunnel client's own `init` | Runs `init` with a fixed argument list; never writes the key. |
| Runtime key | The user, in their own window | Never typed into the page, never stored, never passed by the control center. A generated start script prompts for it locally. |
| Offline proof | `tunnel-client dev proxy` | Runs it and sends an MCP `initialize`; needs no key, no tunnel, no network. This is the strongest check and is fully automatable. |
| Is the tunnel running | `tunnel-client` health listener | Polls `http://127.0.0.1:<port>/readyz` and shows a live green or red. |
| Connector in ChatGPT | The user, by hand | Shows the current steps and the tunnel ID to copy. Cannot create or see it. |
| End-to-end proof | The jobs folder | Watches for the first job that arrives after the tunnel is ready and follows it to completion. A job in the folder is proof that ChatGPT, OpenAI, the tunnel, the launcher and TaskWeave all work, with no credentials involved. |

What no check can establish, and the page must say so: that the runtime key is valid (`doctor` only checks it is set; a wrong key fails when `run` connects), that the organization roles have propagated, that the plan allows custom connectors, and that the connector exists. The first-job watcher is the only evidence for those.

## 3. Decisions

1. **Windows only in this stage.** The README's guide was verified only on Windows 11 with tunnel-client 0.0.17 and 0.0.18. Other systems see an explanation and the README link, not an unverified launcher. The generators are pure functions and are tested on every platform; only the process checks need Windows.
2. **The launcher carries the settings as variables by default**, not `--profile`/`--config`. If the tunnel client is started from the Microsoft Store build of PowerShell, a settings file under `%LOCALAPPDATA%` is invisible to it (README, "Windows: a profile or settings file is not found"). The profile variant, which lets model, effort and cost-cap changes apply to the next job without a restart, is offered only when the settings file is outside `%LOCALAPPDATA%`. The page warns when the jobs folder is under it.
3. **The control center never sees the runtime key.** No field, no environment passthrough, no logging. The key is supplied as `env:` (prompted by the start script) or `file:` (a path the user chooses; its content is never read by TaskWeave). Everything the control center runs gets an environment with every `*KEY*`, `*TOKEN*` and `CONTROL_PLANE*` variable removed.
4. **No automatic download of the tunnel client.** It is a third-party, unsigned executable. The page validates a path the user chose (a regular file named `tunnel-client` or `tunnel-client.exe`, not a link, and `--version` answers) and shows the official release link and the SHA-256 comparison from the README. A "download for me" button can be added later; it is not part of this stage.
5. **Only fixed argument lists, never a shell.** The control center runs the tunnel client with a short allow-list of invocations: `--version`, `init`, `dev proxy`, `doctor`. `run` is **not** started by the control center: it is long-lived, needs the key and belongs to the user's own window (the start script). `doctor` is also left to the start script, because without the key in the environment its result would be a guaranteed, uninformative failure.
6. **A setup-check mode for TaskWeave itself.** Proving the launcher means starting TaskWeave through it, which today would recover queued jobs, mark dead ones `server_restarted` and write the heartbeat in the real jobs folder. A new `taskweave --transport stdio --setup-check` validates the whole configuration (workspace, CLI, limits) and serves the MCP handshake over a throwaway jobs folder that is deleted on exit. The generated launcher forwards extra arguments (`%*`) so the check runs the real launcher unchanged.
7. **Two PRs.** PR A: generators, `--setup-check`, launcher proof, tunnel-client discovery, `dev proxy` check. PR B: tunnel profile, start script, readiness polling, first-job watcher, the page. Each leaves the product working and documented.

## 4. Design

### 4.1 Generators (pure, tested everywhere)

A new module `tunnel_setup.py`, no I/O beyond what each function names.

- **`launcher_text(values, root, variant)`** returns the `.cmd` text. Rules, each with a test:
  - `@echo off` first and nothing that prints to stdout; stderr is appended to `taskweave-stderr.log` next to it;
  - every value goes through `set "NAME=value"`; `%` is doubled, a value containing a double quote, a newline or a NUL is refused;
  - **non-ASCII paths are refused** with a plain explanation. A `.cmd` file is read in the console code page, and `chcp 65001` prints to stdout, which corrupts the MCP stream. This is a known limit of v1, not a silent mangling;
  - `TASKWEAVE_MAX_PERMISSION_MODE` is always written, from the profile's cap, defaulting to `read_only`;
  - the variables variant sets workspace, jobs folder, CLI path, cap, concurrency and timeout; the profile variant sets only `--profile` and `--config`, and refuses a settings file under `%LOCALAPPDATA%`;
  - ends with `exit /b %ERRORLEVEL%`.
- **`tunnel_command(launcher_path)`** returns the value for `--mcp-command`: `cmd.exe /d /c` plus the path with **forward slashes**, double-quoted when it contains a space. UNC paths are refused. This is the single place the slash rule lives; the page shows it with the reason.
- **`start_script_text(tunnel_client, profile, key_source, port)`** returns a PowerShell script and a one-line `.cmd` wrapper. It runs `doctor --profile ... --explain`, stops on `RESULT fail`, then `run`. For `env:` it prompts with `Read-Host -AsSecureString` and converts in memory, so it works in Windows PowerShell 5.1 and PowerShell 7 (the README's `-MaskInput` is 7 only). For `file:` there is no prompt. The key never touches disk or the command line.
- **`validate_tunnel_id(text)`** accepts `tunnel_` plus 32 lowercase letters or digits, optionally with a 4-character namespace between (the README's rule) and nothing else.
- **`hint_for(layer, text)`** is a table from the README's troubleshooting rows to short hints: backslashes in `command`, port 8080 taken, key variable unset, `502`/`stdio MCP command failed`, profile not found, role not propagated. Table-driven so the wording is testable and shared with the README.

Files are written only into one folder the user chose (default: the installer's root), with fixed names, never overwriting without an explicit confirm, keeping a `.bak` of the previous version as `settings.write_profiles` does, and never following a link.

### 4.2 Process checks (Windows, run by the control center)

All through one small runner with the guardrails of section 6.

1. **Launcher proof.** Spawns exactly what the tunnel client will: `cmd.exe /d /c <forward-slash path> --setup-check`, feeds the README's `initialize` / `initialized` / `tools/list` lines, closes stdin, and expects exactly two JSON lines, `serverInfo.name == "TaskWeave"` and the eight tool names. A different count names the cause (0 lines: read the stderr log, shown redacted; more than 2: something echoes to stdout).
2. **Tunnel client found.** Path from the page, else `where tunnel-client`, else `%LOCALAPPDATA%`-free default locations. Shows the version. Never required before step 1.
3. **Offline proof.** `tunnel-client dev proxy --mcp-command <command> --print-json --duration 60s`; reads the JSON line, accepts the `mcp_url` only if its host is `127.0.0.1` or `localhost` (tool output is data, not instructions), POSTs `initialize` with the README's headers and expects `serverInfo.name == "TaskWeave"`, then stops the proxy and its process tree. `502` or `stdio MCP command failed` maps to the slash and launcher hints.
4. **Profile.** `tunnel-client profiles list` to detect an existing profile (reuse it, never `--force`); otherwise `init --sample sample_mcp_stdio_local --profile <name> --tunnel-id <id> --mcp-command <command>`. The tunnel ID is validated first and is not a secret; the page treats it as private configuration. TaskWeave reads the generated file's `listen_addr` (read only) to know the readiness port and checks that the port is free before starting anything.

### 4.3 Readiness and the first job

- **Readiness.** `GET http://127.0.0.1:<port>/readyz` from the control center every two seconds while the page is open: loopback only, the port an integer from 1024 to 65535, fixed path, body capped, no redirects followed. `200 ready` is green; connection refused says the tunnel client is not running; anything else shows the (capped) reason and the README's wait-and-retry advice.
- **First-job watcher.** From the moment the readiness check turns green, the page shows "Waiting for ChatGPT's first job" and polls the profile's jobs folder through the existing thread listing for a job created after that moment, then follows it to a final state. A completed job is the end of the journey. The page also offers the README's Step 5 prompts to copy ("List the TaskWeave tools you can use", then the read-only summary job).
- Because the watcher needs the same jobs folder as the launcher, it refuses to run if the launcher's folder and the profile's differ and says so.

### 4.4 Screens

A new **Connect** section in the control center, reached from the wizard's ChatGPT tab. Windows only; elsewhere it explains and links the README.

1. **Prepare on OpenAI** (checklist, nothing to check): tunnel and ID, runtime key, roles (30 minutes), a ChatGPT plan that allows custom connectors, tunnel associated with the right workspace. Links to the official guide.
2. **Launcher.** Variant choice with the reason, a preview, *Write the file*, then the launcher proof as a green or red line.
3. **Tunnel client.** Path, version, release link and SHA-256 note. Optional offline proof.
4. **Tunnel profile.** Tunnel ID, key source (`env:` prompt or `file:` path), *Create profile*, then the generated start script and its location.
5. **Start and watch.** Instructions to run the start script in a window of their own and leave it open, live readiness, then the first-job watcher and the test prompts. The connector steps (README Step 4) sit here with the tunnel ID ready to copy and a note that a healthy tunnel does not create the connector.

Every step can be skipped or done by hand; a failed automated step shows its hint and the README link and never blocks the next one.

## 5. Tests

- **Everywhere (Linux, macOS, Windows):** every generator rule in 4.1 against exact expected text, including `%`, spaces, parentheses and `&` in paths, UNC and non-ASCII refusals, the profile-variant guard, `tunnel_command` quoting, tunnel ID acceptance and rejection, the start script's key handling (the key never appears in any generated text; both key sources), the hint table, and the file writer (fixed names, no overwrite without confirm, `.bak`, links refused).
- **`--setup-check`:** the real configuration is validated, the real jobs folder is untouched (no heartbeat, no recovery, no queued job started), the throwaway folder is deleted, exit code and stdout contain only MCP lines. Runs on all platforms with the stub CLI.
- **Control-center routes:** token, `Origin`, JSON and `Host` guards on every route, allow-listed invocations only, one operation at a time, output capped and redacted, the tunnel client path validation, the readiness poller's loopback-only and port rules (a hostile `mcp_url` or port is refused), and the key never accepted or echoed.
- **Windows, against stubs (`tests/fake_tunnel_client.py`, like `fake_claude.py`):** the launcher proof through a real `cmd.exe /d /c` with a forward-slash path with a space; `dev proxy` happy path, 502 path, and a hostile `mcp_url`; `init` refusing to overwrite; readiness 200, refused and not-ready; the first-job watcher with a job written into a throwaway folder. Marked to skip off Windows and run locally per the CI policy (Windows has no CI).
- **Page:** the inline-script guard, and a browser click-through on a throwaway settings file and the stub tunnel client.
- **Manual, README checklist, needs a real OpenAI tunnel, key and ChatGPT workspace:** run the whole Connect flow on a clean Windows account, with a deliberately wrong key (must be diagnosed at `run`, not earlier), with a missing role, and confirm the first-job watcher turns green after the Step 5 prompt. This is the only place real OpenAI behavior is exercised.

## 6. Safety guardrails

1. The control center runs only: its own interpreter, `cmd.exe` on the generated launcher, and the user's chosen tunnel client with the allow-listed arguments. Argument lists, never a shell, never user text in an argument except the validated tunnel ID, profile name and path.
2. Child environments are rebuilt without keys, tokens or `CONTROL_PLANE*` variables. The key is never read, written, logged or relayed, and no route accepts it.
3. Hard wall-clock limits per operation, process trees killed on overrun, one operation at a time.
4. Output returned to the page is capped, redacted and scrubbed of host paths (the existing `redaction` helpers), and rebuilt field by field.
5. Loopback only for every network request; the control center makes no other network call, including no download.
6. Same token, origin, host and JSON guards as every other write route. The control center is still never exposed through a tunnel, and the page says the tunnel client's own admin page (`/ui`) must stay on loopback too.
7. A generated file is never overwritten silently, and nothing is written outside the one folder the user chose.

## 7. Risks and mitigations

- **tunnel-client is pre-1.0 and its CLI and output can change.** Only 0.0.17 and 0.0.18 were verified. Mitigation: parse as little as possible (one JSON line, one `listen_addr`, one version string), treat unknown output as "show it, capped, and point to the README", record the version, and keep every step skippable. A version outside the verified range is allowed with a visible note.
- **A throwaway process touching real job state.** Solved by `--setup-check` rather than by accepting the risk.
- **Quoting is the historic source of failures** (backslashes, spaces, `%`). Mitigation: one generator per rule, exhaustive tests, and the launcher proof running the exact command the tunnel client will.
- **The page cannot see the user's actual window** (Store PowerShell, a different user). Mitigation: the variables variant by default and the warnings in decision 2.
- **False comfort.** A green readiness check does not mean ChatGPT can reach TaskWeave. The page keeps the connector and key caveats beside every green line until the first job arrives.

## 8. Process

- Two PRs as in decision 7, each with the usual Windows (local), Linux and Azure macOS runs; the Windows-only tests are run locally on 3.10, 3.12 and 3.13 and posted with the tested commit.
- README: Steps 2, 3c to 3g and 5 each get a short "or use Connect in the control center" line; the manual steps stay as the reference and the fallback. Release checklist gains the manual run above. CLAUDE.md "Current modules" gains `tunnel_setup.py` and the `--setup-check` rule.
- No new runtime dependency.

## 9. Not in scope

Creating the tunnel, runtime key, roles or connector; waiting for or detecting role propagation; running `tunnel-client run` from the control center; storing or handling the runtime key; downloading the tunnel client; macOS and Linux; auto-start at login or running as a service; non-ASCII launcher paths; other tunnels and reverse proxies (the HTTP transport section of the README covers them); multiple tunnels or channels; changing the permission ceiling from the page.
