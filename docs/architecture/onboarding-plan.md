# Beginner onboarding: one-command install, first-run wizard, tunnel setup

**Status:** proposed 2026-11-01, nothing implemented. Stages 1 and 2 are planned; Stage 3 gets its own plan after they land.
**Base:** main after PR #21.

## 1. Problem

A new user needs about five separate things before a first job runs: a release wheel from a private repository, a virtual environment, a signed-in native `claude.exe`, a settings profile, and (for ChatGPT) the tunnel setup in README Step 3, which alone has seven parts (3a to 3g). Anyone who cannot get a first job running in about five minutes gives up.

What exists today:

| Piece | State |
|---|---|
| `scripts/install.ps1` | Creates the venv, installs a wheel, writes a starter profile, runs `taskweave doctor`. `-Wheel` is mandatory, so the user must already have found and downloaded the wheel. |
| `taskweave doctor` and the control center's Health section | Cover settings, CLI (found, version, flags, signed in), workspace, data folders, jobs folder and jobs, with plain-language hints (`health.run_checks`). |
| Control center | Edits profiles. No first-run flow, and no route that runs a job. |
| Tunnel setup | README Steps 1 to 5, written by hand. |

The goal is to join these into one path: install, open the control center, see green checks, run one real job, copy the client configuration.

## 2. Decisions

1. **Distribution stays private GitHub Releases, never PyPI.** This is the repository's documented contract. The installer is built around the GitHub CLI (`gh`). Public releases or PyPI would simplify Stage 1, but only the maintainer can decide that, and it is not assumed here.
2. **The control center never builds a `JobManager`** (CLAUDE.md, "Current modules", `cancel_requests.py`). The wizard's test task therefore runs in its own process through a `taskweave` subcommand; see 4.1. The control center only spawns it and reports its result.
3. **Installer logic lives in a standalone module under `scripts/`, not in `taskweave_mcp`.** The installer runs where TaskWeave is not installed yet, possibly the first Python on that machine, so it cannot import from the wheel it is about to install. The module uses only the standard library, and pytest imports it by path insertion. `doctor` and the health checks stay in the package.
4. **Windows CI does not exist by design** (GitHub Actions is one Ubuntu job, Azure is macOS only; `tests/test_ci_workflow.py` and `tests/test_azure_pipeline.py` guard that split). Everything testable is therefore written in Python and tested by pytest on Linux and macOS. The `.ps1` is a thin shim that finds Python and calls the module; it gets a manual Windows item in the README release checklist.

## 3. Stage 1: one-command install

### 3.1 Behaviour

1. Find the release wheel:
   - `-Wheel <path>` is always accepted and takes priority. It is the fallback when `gh` is missing.
   - Otherwise, with `gh` installed and signed in, download the latest release's wheel from the hard-coded slug `subhash7476/TaskWeave` (`--pattern "*.whl" --clobber`, into a fresh folder under the install root).
   - With neither, stop with one clear instruction that ends in either of two valid exits: "install the GitHub CLI and run `gh auth login`", or "download the wheel from the Releases page and pass `-Wheel`".
2. Verify the downloaded wheel's SHA-256 against the digest GitHub shows for the release asset (the README already teaches the same check for the tunnel client). A mismatch stops the install.
3. Create the venv, install the wheel, write the starter profile (never overwriting an existing settings file), run `doctor`. All of this exists today.
4. Diagnose the Claude CLI in words a beginner can act on: not found, a `.cmd` or `.bat` shim instead of the native `claude.exe` (refused on Windows), or not signed in.
5. Finish by starting `taskweave-control` and opening the browser. `doctor` output stays as the terminal fallback.
6. Re-running is safe: it upgrades the wheel and keeps the settings.

`scripts/install.sh` does the same on macOS and Linux with the same module.

### 3.2 Tests

- Pytest on the standalone module: wheel discovery order, `gh` present and absent, digest match and mismatch, shim detection, CLI diagnosis messages. `gh` and the network are replaced by fakes.
- Upgrade path, both cases, not assumed: installing the same version again is a no-op, and installing a newer wheel upgrades it, with the settings file unchanged.
- Manual, on a clean Windows user account: the full run, recorded in the README release checklist.

## 4. Stage 2: first-run wizard in the control center

The wizard opens automatically when no profile exists. Settings and Health stay for later changes.

### 4.1 The test task: `taskweave run-test`

A new subcommand builds a `JobManager` in its own process, runs one tiny job and prints JSON. The control center spawns it and relays the result. This keeps the control center's invariant and gives real process isolation: a stuck test cannot wedge the page.

**Guardrails (the contract the implementation is reviewed against):**

1. **Minimal profile.** Uses the wizard's profile values for the CLI and workspace, and nothing else from it: no data folders, no attachments, no model or effort choices beyond the CLI default.
2. **Read-only, whatever the profile says.** The permission mode is `min(profile cap, read_only)`.
3. **Zero tools.** The prompt asks for a fixed reply and the job runs with the tool-free policy. If the policy cannot guarantee no tools for a mode, the test fails closed instead of running with tools.
4. **Short hard timeout.** A small fixed limit (default 120 s), enforced by the watchdog and by the spawning route.
5. **Cost cap.** A small `--max-budget-usd` set explicitly ($0.50; $0.05 was too low, because creating Claude Code's prompt cache alone costs about $0.25 on a large model and the CLI then stops with `error_max_budget_usd`), and the page states the cap before the click.
6. **Capped result.** The JSON carries status, the reply truncated to a few hundred characters, the redacted reason and the CLI version. No raw output, no host paths.
7. **Throwaway folder.** A `onboarding-test` subfolder of the profile's jobs folder, outside the workspace, excluded from retention cleanup and from the Jobs list's counts, and removed when the test finishes unless it failed.
8. **One at a time.** A second click while a test runs is refused.
9. **Same origin rules as the other write routes:** per-run token, `Origin` check, JSON body, foreign `Host` refused.

The prompt follows the README's manual checklist pattern: reply with an exact marker and do not use tools. A pass means the marker came back.

### 4.2 Screens

1. **Folders.** Workspace and jobs folder, each with a suggested default and a "create it for me" action. A browser cannot give real paths, so a small server-side route lists subfolders, behind the same guards as the other control-center routes (loopback, host check, no linked folders, directories only, bounded). A typed path with validation is always allowed.
2. **Checks.** The existing Health cards as a checklist with each hint. The wizard adds no new check logic and calls `health.run_checks`.
3. **Test task.** The button from 4.1, with the cost note, and a green "ready" state on success. A transient sign-in error says "try again" instead of failing hard.
4. **Hand-off.** Saves the profile and shows the exact command to start the server, then the registration snippet for the client the user picks: the Claude Desktop JSON, or the ChatGPT connector fields (Stage 3 adds the launcher). Without this screen the journey would still end by hand.

### 4.3 Tests

Pytest for the folder-listing route (traversal, linked folders, guards), the `run-test` route (spawns the subcommand, one at a time, capped result) and `run-test` itself against the stub CLI (fixed reply, tool-free, timeout, cleanup, retention exclusion). The page-script guard test and a browser click-through, as for the live tail.

### 4.4 As built

Where the implementation differs from the plan above:

- **Tool-free is a real policy, not a mode.** `read_only` still grants Read, Glob and Grep, so the test needs its own path: `JobRequest.tool_free` selects `claude_policy.policy_for(..., tool_free=True)`, which passes `--tools ""` and no allow list. `run-test` builds the command first and refuses to run unless it carries exactly that (`assert_tool_free`); a provider must advertise `ProviderCapabilities.tool_free`, and only the wizard sets the flag.
- **The installer writes a starter profile**, so "opens when no profile exists" would never fire for an installer user. The installer starts the control center with `--setup` (it opens `#setup`), and the wizard starts from the starter profile's folders. A machine with no profile at all still opens it by itself.
- **The picker falls back** to the nearest existing parent for a folder that does not exist yet (the suggested workspace), instead of an error.
- **A failed test shows the CLI's own message** (an expired sign-in says so) before the status code; sign-in refresh, rate-limit and network wording is marked "try again".
- **Not verified against a passing real CLI on the build machine:** the CLI there reported `loggedIn: false`. The command shape was accepted (the CLI went on to the API call and returned an authentication error, not a usage error); the passing path is covered with the stub and by README checklist item 14.

## 5. Stage 3 (separate plan): tunnel setup

A "Connect to ChatGPT" step that generates the launcher script with correct forward-slash paths and shows the tunnel client's own readiness check. It can only cover the machine side. It cannot create the tunnel, wait for permission changes to propagate (up to 30 minutes), supply the runtime key (which must come from `env:` or `file:`, never be written into a profile or launcher), or create the connector in ChatGPT. The wizard must say so. Over stdio TaskWeave has no HTTP endpoint, so the readiness check refers to the tunnel client's `/readyz`, and a healthy tunnel does not make the connector appear by itself. This is the largest surface and the least automatable, so it waits until Stages 1 and 2 are merged. The full plan is in [`tunnel-step-plan.md`](tunnel-step-plan.md).

## 6. Process

- Each stage is its own PR, with the usual Windows (local), Linux and Azure macOS runs.
- README (Install section gets a five-line beginner path first, the detailed steps move below it), CLAUDE.md "Current modules" and the release checklist are updated in the same PR as each behaviour change.
- Releases attach `install.ps1` and `install.sh` so a user with `gh` can fetch them without a checkout.

## 7. Not in scope

Publishing to PyPI or making releases public; a graphical installer; storing credentials anywhere; automating the OpenAI tunnel or ChatGPT account steps.
