# Stage 3, PR B: tunnel profile, start script, readiness, first-job watcher

**Scope frozen (2026-11-03, review item 2.6).** PR A, B1 and B2 are merged and complete the machine side. No new features go into the Windows tunnel path; only fixes and updates for new tunnel-client versions (`verified_manifest.py`). ChatGPT on other systems, and other remote clients, are planned through OAuth on the HTTP transport instead ([`oauth-http-plan.md`](oauth-http-plan.md)).

Status: reviewed and approved with the changes listed in section 10; fact-finding run done (section 3.1); no code written. Parent plan: [`tunnel-step-plan.md`](tunnel-step-plan.md) (sections 3, 4.1 to 4.5, 6). PR A (PR 24, merged as 899b119) delivered the launcher, `--setup-check`, launcher proof, tunnel-client discovery and the offline `dev proxy` check.

This document narrows the parent plan's PR B scope into something reviewable, says what is **not known** and how each unknown gets resolved before code depends on it, and lists the questions the reviewer is asked to answer.

## 1. Goal

After PR A the Connect page can prove that a tunnel client, started offline, reaches TaskWeave through the generated launcher. PR B closes the machine side: create the tunnel profile, give the user a start script that keeps the runtime key out of TaskWeave, show live readiness, and show the first real job arriving from ChatGPT. When PR B is done the only things the user does outside TaskWeave are the OpenAI-side steps (tunnel, key, roles, connector) that no check can reach.

## 2. Proposal: split into B1 and B2

Recommendation: two PRs, because their risk is different.

| | B1: profile and start script | B2: readiness and first-job watcher |
|---|---|---|
| New behavior | Runs the third-party `init` and `profiles list`; writes two files; shows the tunnel command and key handling | Polls one loopback URL; reads the jobs folder read-only; UI states |
| Risk | Third-party executable with a new argument list; file writes; key handling | Loopback networking; correctness of "first job after ready" |
| Needs real tunnel-client facts | `init`, `profiles list`, `listen_addr`, `doctor`, stdio failure policy | `/readyz` (cannot be exercised offline, see 4.1) |
| Leaves the product | Working: a user can create the profile and start script, then follow the README for the rest | Working: readiness and watcher are additive |

The parent plan's decision 9 said "two PRs: A and B". Splitting B changes that count to three, and the reviewer should say whether that is wanted or whether B should be one PR.

## 3. Facts that are not known yet, and how they get resolved

PR B depends on tunnel-client behavior that was verified only on 0.0.17 and 0.0.18, from the README's manual run. 0.0.19 is verified for `--version` and `dev proxy` only. Code must not be written against a guess. The first task of B1 is a **fact-finding step**, run against the newest official tunnel-client release, whose results are written into the manifest and this plan before any code depends on them.

Each item below states what is unknown, how it is checked, and what the plan does if the answer is bad.

| # | Unknown | How it is checked | Offline? | If the answer is bad |
|---|---|---|---|---|
| F1 | Exact `init` argument list on the newest version, the path of the file it writes, and whether it refuses to overwrite | Run `init` into a throwaway `%APPDATA%` (set `APPDATA` for the child to a scratch folder), with a fake tunnel ID | yes | Fall back to documenting `init` as a manual step; B1 ships the start script only |
| F2 | What the generated profile says about the runtime key (a variable name, a `file:` form, nothing) | Read the generated file from F1 | yes | **Invariant, not a default:** the start script takes the variable name from a line scan of the generated profile, and B1 reports a plain error when the profile names no key reference. It never falls back silently to `CONTROL_PLANE_API_KEY`, because a variable the profile does not name is set and quietly unused. A test covers a profile naming a nonstandard variable (the script sets exactly that one) and one naming none (error) |
| F3 | `listen_addr` line shape | Same file | yes | Ask the user for the port (parent plan, section 4.2.4) |
| F4 | `profiles list` output shape | Run in the scratch `APPDATA` | yes | Detect an existing profile by checking for the file path from F1 instead |
| F5 | Whether `MCP_STDIO_FAILURE_POLICY=exit` makes a failing stdio child end the client, and whether `dev proxy` honors it | Run `dev proxy` in front of a launcher that exits immediately, with and without the variable | yes | If `dev proxy` ignores it, the broken-launcher proof moves to the manual checklist and the start script still sets it |
| F6 | `/readyz` and `/healthz` behavior | **Cannot be checked offline.** They exist only while `tunnel-client run` runs, which needs a real key and reaches OpenAI | **no** | See 4.1 |
| F7 | `doctor --profile P --explain` output and its exit code on the newest version | Run `doctor` against the F1 profile with no key set (a guaranteed, harmless failure; in the real script `doctor` runs with the key set, so this only establishes the output and exit-code shape) | yes | The start script stops on a nonzero exit code only (never on the `RESULT fail` text) and prints the output unchanged |
| F8 | The exact argument shape of `run` (the script's last line) | `run --help` and `help quickstart`, which are version-truthful and offline | yes | Emit `run` exactly as the README shows and add a manifest gap row for it |

F1 also records **everything `init` wrote**, not only the profile: the scratch `APPDATA` is listed before and after, and every new file or folder is noted (logs, state, other directories). The guardrail 7 exception (section 4.2) is granted only for what that listing shows.

Running F1 to F5 and F7 means downloading and running the unsigned third-party release. As in PR A: the owner is asked first, the zip's SHA-256 is compared to GitHub's digest, it is extracted into its own empty folder, run only with a scratch `APPDATA`, no network use is intended, and the folder is deleted afterwards. The owner's OK is requested **each time**, and the plan does not assume it.

### 3.1 Results of the fact-finding run (2026-11-02, tunnel-client 0.0.19)

Run offline from the official zip (size and SHA-256 matched GitHub's digest), extracted into its own folder, with no key set and no network use intended. Everything downloaded and created was deleted afterwards. Observations, not guesses:

- **F1, `init`.** `init --sample sample_mcp_stdio_local --profile P --tunnel-id T --mcp-command C` works and exits 0, printing "Created profile P at <path>" and setup links. Run again it exits 1 with `profile "P" already exists; pass --force to replace it`. It wrote exactly one file, the profile. **The profile directory on 0.0.19 is `~/.config/tunnel-client` (`$XDG_CONFIG_HOME/tunnel-client` when set), not `%APPDATA%\tunnel-client` as on 0.0.17 and 0.0.18.** It can be overridden with `--profile-dir` (also on `profiles` and `doctor` and `run`) or `TUNNEL_CLIENT_PROFILE_DIR`. Overriding `APPDATA` or `USERPROFILE` in the child environment does **not** redirect it. `init` also takes `--health-listen-addr`, `--control-plane-api-key-ref` (default `env:CONTROL_PLANE_API_KEY`), `--control-plane-base-url`, `--open-web-ui` and `--force`.
- **F2, key reference.** The generated profile has `control_plane:` with `tunnel_id: "..."` and `api_key: "env:CONTROL_PLANE_API_KEY"` (quoted), so the variable name can be line-scanned from `api_key:`. The sample is multi-section YAML with comments and blank lines; the scan must tolerate them.
- **F3, port.** `health:` has `listen_addr: "127.0.0.1:8080"`, as on 0.0.17 and 0.0.18. `init --health-listen-addr` sets it, and `run` supports `health.url-file` (writes the health base URL after start-up). B1 can therefore choose the port itself rather than only scan for it.
- **F4, `profiles list`.** Plain output is `name<TAB>path`; `--json` gives `[{"name": ..., "path": ...}]`. B1 uses `--json`.
- **F5, stdio failure policy.** `MCP_STDIO_FAILURE_POLICY` is a documented environment variable of `run` (values `restart`, the default, and `exit`). With `dev proxy` in front of a command that exits at once, the default logs "stdio MCP command failed; restarting child" in a loop and the proxy stays up answering 502; with `exit` it logs "stdio MCP command failed; requesting tunnel-client shutdown". The proxy process was still alive 3 seconds later, so how quickly the client ends was not established.
- **F7, `doctor`.** `doctor --profile P --explain` prints `CHECK name PASS|FAIL|SKIP` lines, then `RESULT fail` and `EXIT_CODE 2`, and the process exits 2. With no key it fails on `control_plane_api_key`. It also prints a `codex_plugin SKIP` line that is irrelevant here. Run with the control-plane URL pointed at a closed loopback port so it could not reach OpenAI.
- **F8, `run`.** `init` prints the next step as `tunnel-client run --profile P`; `run --help` documents `--profile`, `--profile-dir`, `--health.url-file` and `--mcp.stdio-failure-policy` (the flag form, which the plan still avoids in favor of the environment variable).
- **F6, `/readyz`:** not checked, as planned (needs a real key).

**Not established, and open for B1:** whether 0.0.19 also reads the old `%APPDATA%\tunnel-client` directory (the test replaced `APPDATA`, so an existing 0.0.17/0.0.18 profile was never visible to it). The owner's machine has such a directory from earlier versions, and it was not touched.

**Effects on the design:**

1. **Always pass `--profile-dir` explicitly** to `init`, `profiles list`, `doctor` and the generated start script, and show that folder to the user. A fixed, TaskWeave-chosen folder removes the version difference. Candidate: a `tunnel-profiles` folder inside the folder the user chose for the launcher, which also brings the profile **inside** the one folder guardrail 7 already allows. If that holds, the guardrail 7 exception for `init` is no longer needed. This is recommended; the cost is that a user with an existing profile elsewhere has to create a fresh one, which is cheap.
2. The start script uses `run --profile P --profile-dir D` and `doctor --profile P --profile-dir D --explain`.
3. B1 chooses the health port (default 8080, free-port checked) and writes it with `--health-listen-addr`, so the line scan for `listen_addr` is only a fallback for a reused profile.
4. `profiles list` detection uses `--json`.
5. `doctor` success/failure is the exit code (0 against 2); the `RESULT` text is shown, not parsed.
6. The manifest gains 0.0.19 for `init`, `profiles list`, the profile layout (`api_key`, `listen_addr`, `tunnel_id`), `doctor` and the stdio failure policy (as an environment variable with `dev proxy`), not for `/readyz`. The manifest's directory row changes: 0.0.17 and 0.0.18 `%APPDATA%\tunnel-client`, 0.0.19 `~/.config/tunnel-client`.
7. A mistake made during the run, recorded so it is not repeated: the first `init` was run with `APPDATA` and `USERPROFILE` overridden and still wrote its profile into the real home folder. It was found at once, the file and the folder it had created were removed, and the run was repeated with `--profile-dir`. B1's tests must pass `--profile-dir` to the stub for the same reason, and the stub should fail loudly if it is not given.

## 4. Design

### 4.1 The readiness endpoint cannot be verified without the user's credentials

`/readyz` is served by the running tunnel client. Exercising it for real needs a real tunnel, key and network. Neither CI nor the maintainer's offline fact-finding can do it. Decisions:

1. The code treats `/readyz` as **advisory**: `200` with body `ready` is shown as green; connection refused as "the tunnel client is not running"; anything else as "not ready yet, here is what it returned (capped)". Nothing is ever concluded from a non-200 other than "not ready yet".
2. The manifest row for `/readyz` stays at 0.0.17 and 0.0.18 and is **not** extended to the newest version by this PR. A test keeps that gap pinned, as PR A did for 0.0.19.
3. The README's checklist gets a manual item: with a real tunnel and key, confirm green on the newest version, and update the manifest when done. This is the only place the endpoint is truly exercised.
4. The first-job watcher (4.3) is the real end-to-end evidence and does not depend on `/readyz`: it can be started by the user without readiness (a "watch for a job now" button), so a wrong readiness assumption cannot block the user.

### 4.2 B1: profile and start script

**Profile creation** (`POST /api/connect/profile`, Windows only, write guard, one operation at a time):

- Inputs: tunnel ID (validated by `validate_tunnel_id`), profile name (fixed default `taskweave`; if a field is offered it must match `^[a-z0-9][a-z0-9_-]{0,31}$`).
- Runs `tunnel-client profiles list` first. If the profile exists: report it and **never** pass `--force`. Reuse is the default.
- Otherwise runs the F1-verified `init` argument list, built from fixed strings plus the validated tunnel ID, profile name and `tunnel_command(launcher)` (the same single-source command PR A uses, without `--setup-check`). No shell. Child environment from `child_env`, which drops keys, tokens, `OPENAI_*` and `CONTROL_PLANE*`.
- `init` writes under the tunnel client's own directory (`%APPDATA%\tunnel-client`), not under the folder the user chose. The exception to guardrail 7 is defined once, next to the guardrail in the parent plan (section 6): files written by the tunnel client's own `init`, exactly those F1 listed, and nothing TaskWeave writes itself. Reviewed and accepted.
- The tunnel ID is configuration, not a secret, but is treated as private: never logged, never in an error message (scrubbed with `_scrub`), never written to TaskWeave's own settings. Before the profile exists the page holds it in memory only. After `init` succeeds it is already in the profile file, so the connector step reads it back from that file with the same narrow line scan used for `listen_addr` (validated with `validate_tunnel_id`; when the scan finds nothing the page asks again). TaskWeave therefore never becomes a second place the ID lives, and a page reload does not lose it.
- Result fields rebuilt by name: `created` or `exists`, profile name, profile path (shown relative to `%APPDATA%` form), the port from the F3 line scan or `null`, the tunnel-client version and `verified`.

**Start script** (`POST /api/connect/start-script`, preview and write, same guard and file-writer rules as the launcher):

- Two files with fixed names in the chosen folder: `taskweave-tunnel.ps1` and `taskweave-tunnel.cmd` (a one-line wrapper that runs the `.ps1` with `-NoProfile -ExecutionPolicy Bypass -File`, because a user double-clicking a `.ps1` would otherwise get nothing). Same writer as the launcher: fixed names, no overwrite without confirm, `.bak`, links refused, ASCII with CRLF.
- Script content, in order:
  1. Set `MCP_STDIO_FAILURE_POLICY=exit` for this process (the environment variable only; never the flag or YAML key).
  2. Obtain the key. `env:` mode: prompt with `Read-Host -AsSecureString` and convert in memory with `[System.Net.NetworkCredential]`, which works in Windows PowerShell 5.1 and PowerShell 7 (the README's `-MaskInput` is 7 only). Set, for this process only, the variable **the generated profile names** (F2: derived by line scan at generation time, an error when none is found). `file:` mode: no prompt, and TaskWeave never reads the file. The file path is validated only as a syntactically safe absolute path.
  3. Run `doctor --profile <name> --explain` (F7) with the key set, so it is a real pre-flight that names a problem before `run` connects; stop with a clear message on a nonzero exit code.
  4. Run `run` with the argument shape F8 recorded.
- The key never appears in any generated text, on any command line, in a file, or in the output. A test asserts this by generating the script with a sentinel string as the "key" and the key-source value and checking the sentinel is absent.
- The script prints a plain line telling the user to leave the window open, and what the exit policy means.
- `-ExecutionPolicy Bypass` on the wrapper is accepted (per process, that one file). It is ignored when Group Policy sets the policy, which fails confusingly on a managed machine, so the `.cmd` wrapper prints a one-line hint when the script exits at once without output: "If nothing happened, your administrator may restrict scripts; open PowerShell and run the .ps1 file from there."
- The script path with spaces is quoted; `%`, quotes and non-ASCII paths follow the launcher's refusal rules.

**Page:** Connect steps 4 and 5 from the parent plan become real: tunnel ID field, key-source choice with the reason for each, *Create profile*, *Write start script*, then the instructions.

### 4.3 B2: readiness and the first-job watcher

**Readiness** (`GET /api/connect/ready?port=N`):

- Loopback only, fixed path `/readyz`, port an integer 1024 to 65535, the default taken from the profile scan or 8080. Reuses `loopback_request` (no proxy handler, no redirects, capped body), so `HTTP_PROXY` cannot divert it.
- The route returns a rebuilt `{state: ready | not_ready | down | error, status, reason}`; the page polls every two seconds only while the Connect page is visible and the tab is foregrounded, and stops otherwise.
- The control center makes no request of its own to anything but loopback (parent guardrail 5, unchanged).

**First-job watcher** (`GET /api/connect/first-job?since=<iso>`):

- "First job after" means a job whose `created_at` is later than the moment the user pressed *Watch*, **not** the moment `/readyz` turned green. This removes the dependency on readiness (4.1.4) and avoids missing a job created in the gap between the two.
- Reads the jobs folder read-only through the existing thread/job listing helpers; it never opens a job's output. It returns only fields it rebuilds: job id (or a short prefix), status, created time, and the mode the job ran in. No prompt text and no result text are relayed.
- A job created by the wizard's test task, by `taskweave run-test`, by the Claude Desktop path or by the user's own `curl` would also satisfy "a job arrived". The page therefore says plainly that a job in the folder shows that **something** submitted a job; it counts as ChatGPT-through-the-tunnel only if the user ran the Step 5 prompt from ChatGPT. This is a limit of the evidence, stated in the UI, not hidden. (The `onboarding-test` subfolder is already ignored by the listing, so wizard tests do not trigger it.)
- Refuses with an explanation when the launcher's jobs folder and the folder being watched differ (parent plan, 4.3). The **variables** launcher carries a `TASKWEAVE_JOBS_DIR` line (read from the file TaskWeave itself wrote); the **profile** launcher has none by design, so it is compared against the saved profile's jobs folder instead. Refuse only when they genuinely differ.
- `since` is validated on the server like the port: an ISO-8601 timestamp, bounded length, not in the future by more than a small skew, else 400.
- The watcher caption reuses the manifest's note: from 0.0.19 a stdio child restart is not a failure signal, and a job in the folder proves only that something submitted one.
- A completed job ends the journey; failed, timed-out and cancelled jobs are shown as what they are and the watcher keeps waiting for a later one.

### 4.4 Manifest, README, CLAUDE.md

- `verified_manifest.py` gains the newest verified version for exactly the surfaces F1 to F5 and F7 touched; `/readyz` and the full stdio-restart-through-`run` behavior stay unextended. The existing test that pins the 0.0.19 gap is updated to the new, smaller gap, in the same PR.
- README: Steps 2, 3c to 3g and 5 each get a "or use Connect" line; the verified paragraph, the "tunnel client shuts itself down" sentence in Step 3g and the `exit status 2` row are updated with what F5 actually showed. A manual checklist item is added for `/readyz` and the wrong-key case.
- CLAUDE.md "Current modules": `tunnel_setup.py` additions, the start-script rule (never contains or reads the key), and the watcher's read-only rule.

## 5. Tests

- **Everywhere:** the start script text for both key sources against exact expected text; the sentinel test (the key never appears); path edge cases (space, `%`, `&`, parentheses, UNC and non-ASCII refusals); the profile-name and tunnel-ID validators; the writer rules (fixed names, `.bak`, no overwrite without confirm, links refused) for the two new files; the manifest and README agreement test with the new version; the hint table for the new signatures (F5, F7).
- **Control-center routes, stubbed tunnel client** (`tests/fake_tunnel_client.py` gains `init`, `profiles list`, `doctor`, shaped by what F1 to F7 actually showed, never by this plan's guesses): guards on every new route; `init` argument list asserted exactly; no `--force`; existing profile reused; one operation at a time; child environment stripped of key-like variables (a test sets `CONTROL_PLANE_API_KEY` and `OPENAI_API_KEY` in the parent and the stub reports what it received); tunnel ID absent from every response and log line that is not the intended echo; readiness against a local stub server for 200, 503, refused and a hostile port; a proxy environment variable not diverting the request; the watcher with job folders written by the test, including a job created before *Watch*, one wizard test job, and one failed job followed by a completed one.
- **Windows-only, local:** the start script through a real PowerShell (5.1 and 7 if both exist), against the stub tunnel client: the `.cmd` wrapper runs, the `file:` path works end to end with a fake key file, the child receives `MCP_STDIO_FAILURE_POLICY=exit`, and the variable set is the one the profile names. The `env:` prompt itself is **not** automated: `Read-Host -AsSecureString` reads the console host, not piped stdin, so a piped sentinel would capture nothing. That path is covered by exact script-text tests and by the manual checklist. Run on 3.10, 3.12 and 3.13 with results posted per the CI policy.
- **Page:** the inline-script guard and a browser click-through on a throwaway settings file, stubbed tunnel client and a scratch home folder (the PR A trap: tests must never write into the real home folder).
- **Manual, needs real OpenAI credentials, not done by this PR:** the full flow with a deliberately wrong key; `/readyz` green on the newest version; the first-job watcher turning green after the Step 5 prompt from ChatGPT.

## 6. Safety checklist for this PR

1. The runtime key is not a parameter of any route, is never read by TaskWeave, never appears in generated text, logs or responses, and the sentinel test proves the generator side.
2. The control center runs only the allow-listed invocations: `--version`, `profiles list`, `init`, `dev proxy` (and `doctor`/`run` only inside the generated script, run by the user). It never starts `run`.
3. Every child environment comes from `child_env`.
4. Output is capped, redacted and rebuilt field by field. Tunnel client output is data, not instructions.
5. The watcher never relays prompts or results.
6. No download by the product. The fact-finding download is a maintainer action done under the owner's per-time approval, not product behavior.
7. The control center is still never exposed through a tunnel; the page repeats that the tunnel client's own `/ui` page must stay on loopback.

## 7. Risks

- **Real behavior differs from the plan.** Mitigation: F1 to F7 are resolved first, results written into this document, and tests are shaped by observed output.
- **`/readyz` shape changed in a newer release.** Mitigation: advisory only (4.1), manifest gap pinned, manual item.
- **The watcher over-claims.** Mitigation: the UI says what the evidence is.
- **Key handling regressions.** Mitigation: the sentinel test, the stripped child environment test, and the route that has no key field.
- **Start script prompts differ between PowerShell 5.1 and 7.** Mitigation: `-AsSecureString` path, tested in both where installed.

## 8. Process

- Branch from `main`; B1 first. Each PR updates README, CLAUDE.md and these docs in the same PR. Windows tests run locally on 3.10, 3.12 and 3.13; Linux and Azure macOS run only when the owner starts them; results are posted on the PR with the tested commit.
- Merge with a merge commit, no force-push, after the owner says so.
- The repository hygiene scan (host paths, tunnel IDs, key-shaped strings; `tests/test_ci_workflow.py` runs it) before each push.
- No new runtime dependency.

## 9. Questions for the independent reviewer

1. **Split.** Is B1/B2 the right cut, or should B be one PR? Is anything in B1 better placed in B2?
2. **Fact-finding first.** Is it acceptable to write the code only after F1 to F7 are resolved, even though that delays B1 by one owner-approved download? Is there any fact in section 3 that should be on the list and is not?
3. **`/readyz` as advisory.** Is it safe to ship the readiness light without a real-credential verification of the newest version, given the pinned manifest gap and the manual checklist item? Or should B2 wait for the manual run?
4. **Watcher evidence.** Is "a job created after *Watch*" an honest enough signal, given that anything can create a job? Is the UI wording in 4.3 enough, or should the watcher also check the job's origin if the job metadata records one (the plan has not confirmed that it does)?
5. **Guardrail 7 exception.** Is it acceptable that `init` writes under `%APPDATA%\tunnel-client` through the third-party tool, with the wording proposed in 4.2?
6. **Tunnel ID in memory only.** Is holding the ID in the page's memory only, and asking again after a reload, the right trade-off against convenience?
7. **Start script and execution policy.** Is `-ExecutionPolicy Bypass` on the generated wrapper's own `.ps1` acceptable (it affects only that process and only that file), or should the wrapper avoid it?
8. **`doctor` in the script.** Should the script run `doctor` at all, given 0.0.19's output format is unverified, or go straight to `run` and rely on the client's own start-up errors?
9. **Anything this plan trusts that it should not.**

## 10. Revision history

- **Fact-finding done (2026-11-02, 0.0.19).** Section 3.1 records the results. Main finding: the profile directory moved to `~/.config/tunnel-client` in 0.0.19 and the plan's `%APPDATA%` assumption was wrong for it; the design now passes `--profile-dir` explicitly, which may also remove the need for the guardrail 7 exception. `/readyz` is still unchecked.

- Draft for independent review. No code written. Nothing in section 3 has been run yet.
- **Review applied (approved, B1 may start after the owner approves the fact-finding download).** Answers to section 9: split B1/B2 is right (three PRs overall, recorded in the parent plan); fact-finding first is required; `/readyz` advisory is acceptable because the watcher is readiness-independent; the watcher's evidence is honest as worded; the guardrail 7 exception is accepted and now defined once in the parent plan; the tunnel ID is read back from the profile after `init` instead of living only in page memory; `-ExecutionPolicy Bypass` is accepted with a hint for Group Policy; `doctor` stays in the script. Changes made: F8 added (`run` argument shape); F1 lists everything `init` wrote; F2 became an invariant (variable name from the profile, never a silent default); the `env:` prompt test removed from automation (`Read-Host` does not read piped stdin); the profile-variant launcher compares against the saved profile's jobs folder; `since` is validated server-side; the watcher caption reuses the manifest's restart note. Whether job metadata records an origin that the watcher could use (question 4) is still unchecked and is part of B2's first task.
- **As built, B1 (branch feature/tunnel-profile-start-script).** Profile creation and the start script, with the plan's changes: the profile lives in `tunnel-profiles` next to the launcher and every call passes `--profile-dir` (so the guardrail 7 exception for `init` is not needed); creating it needs tunnel-client 0.0.19 or newer (older versions are manual, the flag was not checked on them); the start script takes the key variable from the profile's `api_key` line and errors when there is none; the `env:` prompt is covered by exact-text tests and README item 16, the `file:` path by a real PowerShell run (5.1 and 7) against the stub; the `file:` reference form is accepted by `init` in the stub only (the real form was not run). The port is chosen by the page (default 8080, free-port checked) and written with `--health-listen-addr`. Readiness and the first-job watcher are B2.
- **As built, B2 (branch feature/tunnel-readiness-first-job).** Step 5 of Connect: `GET /api/connect/ready` (port from the query or the profile, default 8080, 1024 to 65535) and `GET /api/connect/first-job` (the server returns its own clock when `since` is absent, so the page never depends on its own; `since` must be an ISO time with a time part and not in the future). Answer to question 4: job metadata records no origin (only `cancel_source` for cancellations), so the watcher cannot tell ChatGPT from any other submitter, and the page says so. The page polls every 2.5 seconds only while the Connect page is visible and the tab is in the foreground, and repaints only its two status areas so typed input is never lost. `/readyz` is unchanged in the manifest (0.0.17 and 0.0.18 only); README checklist item 16 covers it with a real tunnel and key.
