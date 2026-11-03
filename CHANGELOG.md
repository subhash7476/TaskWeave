# Changelog

All notable changes to TaskWeave. Releases are private GitHub Releases; TaskWeave is not published to PyPI.

## Unreleased

### Fixed

- The installer's starter `README.txt` in a new workspace said the coding agent could edit files there. Jobs are read-only by default; it now says that editing needs a write mode enabled in Settings. An existing `README.txt` is not rewritten.
- `ruff check src tests scripts` is clean again (one line in the Health folder check was too long).

### Docs

- The installer does not add TaskWeave to `PATH`. The README and guides 2, 7, 8, 9 and 10 now type `taskweave`, `taskweave-viewer` and `taskweave-control` by their full path, and run `doctor` with `--profile taskweave` (without it, doctor checks only environment variables). The viewer commands use port 8766, because the control center the installer starts already uses 8765.
- The `gh` install command now downloads `SHA256SUMS.txt`, so the installer checks the wheel instead of saying it was not verified. A candidate's tag goes right after `gh release download`; `gh` has no `--tag` option.
- Guide 9 says how to stop the control center, which runs in the background with no window.
- Guide 10 no longer mentions a redacted export that does not exist; redact `doctor --json` output and logs by hand.
- `README.md` had a TAB in place of the backslash in `%APPDATA%\tunnel-client`. `tests/test_guides.py` now fails on control characters in Markdown files and on links in the release notes and changelog to files or headings that do not exist.
- The changelog section dated 2026-11-03 for 0.2.0, which is not released yet, is now the `0.2.0rc1` section it described, and the release notes no longer link to a verification record that does not exist.

## 0.2.0rc3 (2026-11-03)

Third release candidate for 0.2.0. It adds named working folders and the launcher fix below to `0.2.0rc2`; install it with `-Tag v0.2.0rc3`.

### Added

- **Named working folders**, each with its own highest permission mode (`TASKWEAVE_FOLDERS`, or *Working folders* in a settings profile). `start_research_job` takes `folder="<name>"`; the job runs with that folder as its working directory, so write access exists only there. A job's mode must not exceed the folder's mode or the server's permission cap, and a path is never accepted. `list_providers` shows each folder's name and highest mode (no paths); Health lists the folders. One working folder per job: Claude Code 2.1.286 did not enforce deny rules for extra folders, so mixed access in one job is not offered.

### Fixed

- The Connect page's variables launcher now carries the profile's read-only data folders (`TASKWEAVE_DATA_DIRS`) and working folders. Before this it silently left them out, so a data folder saved in Settings never reached the job. Write the launcher again after changing folders.

## 0.2.0rc2 (2026-11-03)

Second release candidate for 0.2.0. It adds the fixes below to `0.2.0rc1`; install it with `-Tag v0.2.0rc2`.

### Fixed

- Claude Code 2.1.317 prints `--output-format json` as one JSON array of every session event when `--restricted` is passed. TaskWeave now takes only the final `result` element, in jobs, the viewer and the setup test, and never returns the other events (they hold host paths, the user name and tool output). Before this fix every job's report was the raw array, cut short, and the setup test failed with *The reply did not contain the expected text*.
- An error result with no text of its own (for example `error_max_budget_usd`) now has a readable report naming the cause, instead of an empty one.
- The setup test's cost cap is $0.50 instead of $0.05. Creating Claude Code's prompt cache alone can cost about $0.25 on a large model, so $0.05 stopped the CLI before it replied.

### Docs

- Windows: the guides, the README and `taskweave doctor` now explain that an npm install of Claude Code gives a `claude.cmd` shim TaskWeave refuses, how to install the native `claude.exe` (`irm https://claude.ai/install.ps1 | iex`), how to check with `where.exe claude`, and how to remove the npm copy.

## 0.2.0rc1 (2026-11-03)

First release candidate for 0.2.0, and the first release with a browser installer, user guides and a Claude Desktop button. 0.2.0 itself is not released yet; the final release will carry the last candidate's files plus the version string and, at most, README and guide edits. Do not use `0.2.0rc1` with Claude Code 2.1.317 or newer, whose output it cannot read (fixed in `0.2.0rc2`).

### Install

- A browser-first Windows install: download the wheel, `install.ps1`, `taskweave_install.py`, `install.cmd` and `SHA256SUMS.txt` into one folder, then double-click `install.cmd`. The installer finds the wheel itself; no command and no file name are typed.
- `install.cmd` runs `install.ps1` with `-ExecutionPolicy Bypass`, which is needed because a browser-downloaded script carries the mark that the default Windows policy refuses. It forwards arguments and the exit code, and pauses only when `TASKWEAVE_NO_PAUSE` is unset.
- The installer uses the one TaskWeave wheel next to it when neither `--wheel` nor `--tag` is given. Two wheels stop and are named; a browser-renamed `... (1).whl` is ignored and named.
- `scripts/make_checksums.py` writes `SHA256SUMS.txt` in GNU format. The installer checks a local wheel against it and stops on a mismatch with a plain message; an explicit `--sha256` still wins, and the `gh` path still uses GitHub's digest.
- Prerequisite messages name the missing program, its official download page and the command that proves it. The installer still does not install other vendors' software.

### Setup, Claude Desktop and ChatGPT

- The first-run setup wizard: folders, health checks, a capped tool-free test task, and the client connection step (PR 23).
- **Add to Claude Desktop**: the Connect step finds `claude_desktop_config.json`, previews the entry, keeps a byte-exact backup and writes atomically. A file that changes after the preview is refused with 409; a file held by a running Claude Desktop is refused with the quit-Claude-Desktop message. The page never shows other servers' values, and it never creates a missing config file.
- The Connect page: launcher generation and proof, tunnel-client detection and offline check, tunnel profile creation, start-script generation with a masked runtime-key prompt, `/readyz`, the readiness light and the first-job watcher (PRs 24 to 26).
- ChatGPT setup is Windows-only by design and still needs OpenAI's tunnel, a runtime key, the *Tunnels* roles and a plan that allows custom connectors.

### Jobs, permissions and clients

- Stable `error_code` values and provider-neutral result fields (PR 13).
- Atomic report writes, expired-thread errors and the distribution check (PR 14).
- Slow job work outside the manager lock (PR 15).
- `taskweave doctor`, the Windows installer and opt-in desktop notifications (PR 16).
- Opt-in thread carry-over (PR 17).
- Read-only attachments (PR 18).
- Cancel a job from the control center (PR 19).
- A timing-race fix in the termination-failure test (PR 20).
- Opt-in live tail for running jobs (PR 21).
- Threads, returned files as artifacts, the control center with profiles and per-job model/effort, the Health section, read-only data folders, and the provider-neutral layer (PRs 4 to 10).
- Every job is read-only by default. `read_write` and `full_repository` are opt-in and capped by the operator's ceiling; `full_repository` is best effort, not a sandbox.

### Guides and release engineering

- Eleven task-focused guides under `docs/guides/`, linked from the README's first screen. Each has the same shape, a plain-words glossary and an "If it does not match" table.
- `tests/test_guides.py` keeps the guides true: links and anchors, required sections, real command flags, tunnel-client commands tied to the verified-versions manifest, step budgets, the plain-words rule and a hygiene message for the guide folder.
- `scripts/compare_dists.py` makes the candidate-to-final carry-over mechanical: only the version string, `README.md` and `docs/guides/` may differ.
- One release-asset list in `scripts/release_assets.py`, checked against the README's release and checksum commands.
- The verification template lives under `docs/release/`, and the verification record is to be created from it there during the real-credential runs; neither ships in the sdist.

### Upgrading from 0.1.0

1. Download the new release's wheel and installer files and run the installer again. Your settings file and jobs are kept; a newer version upgrades the package in place.
2. Run `taskweave doctor --profile taskweave --json` and check `taskweave --version`, typing the command's full path (for example `& "$env:LOCALAPPDATA\TaskWeave\venv\Scripts\taskweave.exe" --version`): the installer does not add it to `PATH`.
3. If you connected Claude Desktop by hand, either keep the existing entry or use the new **Add to Claude Desktop** button. The button writes the profile-based entry and keeps a backup.
4. If you connected ChatGPT, the Connect page can write the same launcher and start script it writes for a new setup. The runtime key is still entered only in the start script's own prompt.

### Compatibility changes

See the README's [Compatibility changes from the pre-release behavior](README.md#compatibility-changes-from-the-pre-release-behavior). The old `claude-research-bridge` command names and `CLAUDE_BRIDGE_*` settings still work for now.

### Known limits

- The ChatGPT path is Windows-only.
- Claude Desktop is not an official Linux application; the guides use the snippet on Linux.
- The release is private. There is no PyPI package and no public download.
- The installers are unsigned. Windows may show a download warning; the guides explain the safe two clicks for a file from this private repository.
- This is a release candidate. The real-credential runs have not been recorded yet; nothing is claimed as verified with real credentials.

### Files in this release

- `taskweave_mcp-0.2.0rc1-py3-none-any.whl`
- `taskweave_mcp-0.2.0rc1.tar.gz`
- `install.ps1`, `install.sh`, `taskweave_install.py`, `install.cmd`
- `SHA256SUMS.txt`

The checksum file protects against a wrong, partial or corrupted download. It does not protect against a malicious release: whoever can replace the wheel can replace the checksum file next to it.

### Pull requests since v0.1.0

| PR | Title |
|---|---|
| 3 | Explain installing, configuring and starting the tunnel client on a new machine |
| 4 | Group jobs into threads and show them as conversations in the viewer |
| 5 | Save text files Claude returns in its report as job artifacts |
| 6 | Add a control center with settings profiles and per-job model and effort |
| 7 | Bring the README up to date with threads, returned files and the control center |
| 8 | Add a Health section to the control center |
| 9 | Make the provider layer provider-neutral (multi-provider groundwork) |
| 10 | Add read-only data folders for read_only jobs |
| 11 | Make CI manual-only: Ubuntu by Run workflow, macOS on Azure, Windows local |
| 12 | Add a manually started Azure Pipelines run for macOS |
| 13 | Add stable error codes, neutral result fields and viewer deep links |
| 14 | Hygiene: atomic report, expired-thread errors, dist check, ruff |
| 15 | Keep slow job work outside the manager lock |
| 16 | Add taskweave doctor, a Windows installer and opt-in desktop notifications |
| 17 | Add opt-in thread carry-over |
| 18 | Deliver attachments to read_only jobs |
| 19 | Cancel a job from the control center |
| 20 | Fix a timing race in the termination-failure test |
| 21 | Add an opt-in live tail for running jobs (TASKWEAVE_STREAM_OUTPUT) |
| 22 | Stage 1: one-command installer (standalone module, thin shims, gh download with SHA-256 check) |
| 23 | Add first-run setup wizard and tool-free taskweave run-test (onboarding stage 2) |
| 24 | Add Connect page, launcher generator and proof, and --setup-check (tunnel step PR A) |
| 25 | Connect: create the tunnel profile and write the start script (Stage 3, PR B1) |
| 26 | Connect: readiness light and first-job watcher (Stage 3, PR B2) |

The 0.2.0 work on this branch (the browser installer, checksums, the Claude Desktop button, the guide checker and guides, the comparison tool, this changelog and the verification template) becomes pull requests before the candidate is tagged; its pull requests will be added to this table when they merge.

## 0.1.0 (2026-10-30)

The first private release: the TaskWeave rename, `TASKWEAVE_*` settings, the private GitHub Release procedure, the MCP tools, background jobs with a fixed workspace, and the first tunnel-client setup notes. Pull requests 1 and 2.
