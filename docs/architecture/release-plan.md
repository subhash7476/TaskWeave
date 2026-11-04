# Release plan: TaskWeave 0.2.0, an easier install, and the user guides

Status: **version 2.2, ready for implementation.** Nothing in it is built, tagged or published. It replaces the first draft after four independent reviews (part 11); the third approved it for implementation, the fourth found no remaining objection, and their findings are folded in.

**How to use this document.**

- **Reviewer:** read parts 1 to 3 (context, decisions, the target reader), part 6 (how the release is proven) and part 9 (open questions). Challenge the decisions in part 2; each has its reason next to it.
- **Implementor** (someone who was not part of the earlier work): read part 5 (repository conventions) first, then only the work package you are assigned in part 4. Each work package states its purpose, dependencies, files, behavior, acceptance criteria, tests and what not to do, so it can be built and reviewed on its own. Part 7 gives the order. Appendix A lists the facts the plan relies on and how to re-check them; appendix B maps the code you will touch.
- **Owner:** parts 2, 7, 8 and 9 hold the decisions only you can make; section 2.3 lists every action that stays with you.

Related documents: [`onboarding-plan.md`](onboarding-plan.md) (the installer, setup wizard and Connect page this release ships), [`tunnel-step-plan.md`](tunnel-step-plan.md) and [`tunnel-pr-b-plan.md`](tunnel-pr-b-plan.md) (the ChatGPT connection), and the README's *Releasing (maintainer)* section (the publish procedure this plan amends).

---

## Part 1. Context and goal

### 1.1 Where things stand

- **One release exists:** v0.1.0 (2026-10-30). Since then roughly 83 commits have landed on `main`, changing 30 source files under `src/` (recount both numbers when this plan is adopted: `git log --oneline v0.1.0..main` and `git diff --stat v0.1.0..main -- src`). They are the review follow-up stack (PRs 13 to 19) and the three-stage onboarding work: the installer (PR 22), the first-run setup wizard (PR 23), and the ChatGPT connection (PRs 24 to 26).
- **v0.1.0 has no installer.** Its assets are the wheel and the sdist only, so the README's "quick way" (download `install.ps1` and `taskweave_install.py`, run them) has nothing to download yet.
- **Never run against anything real** (README checklist items 13 to 16): the installer's `gh` download and SHA-256 path, the setup wizard's test task with a signed-in Claude Code (the Claude CLI was signed out when it was tried), the Connect page with a real tunnel client and runtime key, `/readyz` and a real `run` on tunnel-client 0.0.19, and the first job arriving from ChatGPT. Everything else is covered by automated tests and local browser runs.
- **Distribution is private by contract:** releases are private GitHub Releases of a private repository, never PyPI (README *Releasing*; `CLAUDE.md`). This plan does not change that.

### 1.2 Goal

A person who has never seen TaskWeave and has access to the private repository gets from nothing to **real work done through Claude Desktop (or ChatGPT)** using only written guides and a few double-clicks, and every step of those guides has been followed for real on a clean machine before the release is published.

Two gaps follow from section 1.1, and a third from the second review (section 11):

1. **A real release that carries the installer**, tested against the real download path before anyone depends on it.
2. **Guides**: the README is a complete reference for the maintainer, not a path for a beginner.
3. **Friction that is TaskWeave's own choice**, not a permanent wall: the install path leads with a second tool (`gh`), a typed PowerShell command, and a hand-edited JSON file for Claude Desktop. Part 4 removes those.

### 1.3 The target reader (stated honestly)

**Who the guides are written for:** a person comfortable copying a command into a window and clicking through dialogs, who can ask a technical friend once for help with prerequisites (Python, Claude Code and its sign-in, repository access). They are new to AI agents, not necessarily to computers.

**Who they are not written for:** someone who has never opened a terminal and will not. Several walls are structural and no TaskWeave script can remove them: private distribution; software from other vendors that TaskWeave does not own (Python, Claude Code and its sign-in, Claude Desktop); the OpenAI Platform steps behind the ChatGPT path (tunnel, runtime key, roles, a wait of up to 30 minutes, creating the connector in a web page); and unsigned third-party programs (the tunnel client) that make Windows show warnings. Guide 0 says this plainly rather than overpromising.

**Measurable ease-of-use targets** (checked in part 6, run G):

- **Claude Desktop path, Windows:** after the prerequisites are in place, **zero typed commands**: double-click the installer (it finds the wheel in its own folder, WP1 item 5), click through the Setup page, press *Add to Claude Desktop*. Time from "installer downloaded" to "first real answer": at most 30 minutes for a first-timer.
- **ChatGPT path:** every typed command is copied from a guide or generated by the Connect page; the tester never has to decide a value the page could have chosen.
- Any step a tester cannot finish without outside knowledge is a defect in the guide or the product, not in the tester.
- **On macOS and Linux the install is one Terminal line by design** (a browser download loses the executable bit, so a double-click installer cannot work; D10), so the zero-typed-commands target is a Windows target. Guide 0's timing table says so.

**What a reader on Windows still types or decides after the prerequisites** (the complete list; anything else a tester meets is a defect):

- the prerequisite installs themselves (Python, Claude Code and its sign-in), which belong to other vendors and are out of TaskWeave's reach;
- on the ChatGPT path, the runtime key, typed into the start script's own prompt, which is intentional: no TaskWeave page may ever take it;
- the Windows click-through for unsigned or downloaded files (SmartScreen on `install.cmd`, and on the tunnel client);
- on the ChatGPT path, the OpenAI-side steps of guide 5 and creating the connector in ChatGPT.

Everything between "installer downloaded" and "first result" on the Claude Desktop path is double-clicks, buttons and no more than one prompt.

---

## Part 2. Decisions

Each decision has its reason. Reviewers: this is where to object.

### 2.1 Release mechanics

**D1. Version 0.2.0, with a release candidate first: `0.2.0rc1`, a GitHub pre-release.** The release adds commands (`taskweave run-test`, `taskweave --setup-check`, `taskweave-control --setup`), release files (the installer), and control-center pages (Setup, Connect). The candidate exists because the installer's download path can only be tested against a real release; the installer finds "the latest release" through GitHub's `releases/latest` endpoint, which never returns a pre-release, so a candidate is invisible to a default install; and a version number can never be reused, so a bad `0.2.0` would cost the number. Tags are `v` plus the package version (`v0.2.0rc1`, `v0.2.0`); the candidate is installed with `-Tag v0.2.0rc1` (`--tag` on macOS and Linux). `scripts/check_dist.py` compares the wheel's metadata version with `__version__` as strings, so a release-candidate version needs no code change there; WP7 confirms it by building one.

**D2. The carry-over gate (replaces "the final differs by the version string only").** Real-credential results from the last candidate transfer to the final release **only because** the shipped files are provably the same. The first draft said "version string only", but two shipped files must be allowed to change after the candidate: `README.md` is the wheel's long description (it is in the wheel's metadata and the sdist), and the sdist includes `docs/` except `docs/architecture/` and `docs/prototype-notes.md`, so `docs/guides/` ships in the sdist. The guide walkthrough (run G) exists to find mistakes in the guides, and fixing them must not force a new candidate each time.

The gate is therefore: **the final wheel and sdist, compared with the last candidate's, differ only in** (a) the version string wherever it appears, (b) `README.md`, and (c) files under `docs/guides/`. Any change to anything else (source, scripts, installer files, tests, `pyproject.toml` beyond the version, other docs) means a new candidate and a re-run of the affected runs plus run A. WP7 builds a comparison tool so the gate is mechanical, not a judgement. The sentence that makes this part of the plan: *real-run results from the last candidate apply to the final release, and the artifact comparison is what licenses this.*

**D3. Everything that needs real credentials, an outward-facing action, or a third-party download stays with the owner** (section 2.3). The implementor prepares, scripts and records; they never handle the runtime key, never publish, and never download or run a third-party program without the owner's explicit say-so each time.

**D4. `CHANGELOG.md` is created with this release** (an entry for 0.2.0 and a short one for 0.1.0). Release notes are written from the merged pull-request titles (WP5), not from memory.

### 2.2 Making the install easy (new in version 2)

**D5. The browser is the beginner install path; `gh` is the convenience path.** The release page can be opened by anyone with repository access. Guide 2 leads with: open the release page, download the wheel, the installer files and `SHA256SUMS.txt` into one folder, double-click `install.cmd`. For that to work with nothing typed, the installer must find the wheel itself (WP1 item 5: without it the browser path falls through to the `gh` download). `gh` stays documented second, and the installer's `gh` download keeps working unchanged. One fewer program to install and sign in to for most readers.

**D6. `install.cmd`: a double-clickable wrapper, because a browser download breaks `install.ps1` on a default Windows machine.** A file downloaded through a browser carries Windows' "downloaded from the internet" mark, and the default PowerShell policy for Windows clients (`RemoteSigned`) refuses unsigned scripts with that mark ("not digitally signed"). The `gh` path does not set the mark, so the problem appears exactly when the beginner path is made browser-first. The wrapper runs `powershell.exe -NoProfile -ExecutionPolicy Bypass -File install.ps1`, the same pattern the generated `taskweave-tunnel.cmd` already uses. WP1 starts by proving the wall exists on a real Windows machine (a test creates the mark on a copy and shows the plain call is refused while the wrapper works); if it does not reproduce, the wrapper is kept as a convenience and the guide says less.

**D7. `SHA256SUMS.txt` is published with every release and the installer verifies it automatically** when it sits next to the wheel. In the browser path nobody compares hashes by hand, so automatic verification is what makes a checksum useful. The guide and the installer must say plainly what it is: it protects against a wrong, partial or corrupted download. It does not protect against a malicious release, because whoever can replace the wheel can replace the checksum file next to it. The `gh` path keeps verifying against GitHub's reported digest.

**D8. An "Add to Claude Desktop" button replaces the hand-edited JSON.** Hand-editing `claude_desktop_config.json` is the classic beginner failure. It is built as a button on the Setup wizard's Connect step (not a separate script), with a preview, a backup, an explicit confirmation and an atomic write, and it never shows or logs the file's contents (the file can hold other tools' secrets). Details and guardrails are in WP3. The copy-the-snippet fallback stays. This is a real feature with its own pull request, not a polish item.

**D9. Check-only prerequisite messages; no software installs.** *Changed 2026-11-03 (owner decision, review item 3.2): when no Python 3.10+ is found, the shims download Astral's uv, pinned by version and SHA-256, from PyPI into the install folder, and uv installs a private Python there. Claude Code and other vendors' programs are still never installed.* Original text: The installer and `taskweave doctor` already diagnose a missing Python or Claude Code. WP1 improves the wording (what is missing, the official download page, the one command that proves it works). TaskWeave does not install other vendors' software (for example through `winget`): the package identifiers were not verified, it conflicts with the project rule that the product never downloads or runs third-party installers on its own, and an install that fails halfway is harder for a beginner than a clear instruction.

**D10. Deferred, with the reason and what would bring them back:**

| Deferred | Why | Revisit when |
|---|---|---|
| Prerequisite installer using `winget` or similar | Unverified package IDs; runs third-party installers; see D9 | Package IDs verified and the owner accepts the rule change |
| Start-menu or desktop shortcut | Writes outside the install folder; needs uninstall coverage; small gain once the control center URL is in the guide | After 0.2.0 feedback |
| macOS double-click installer (`.command`) | A browser download loses the executable bit, so it cannot be double-clicked; the guide uses Terminal on macOS and Linux | A signed package is on the table |
| Public release, PyPI, signed installers, MSI, Homebrew | Out of contract (section 9) | An owner decision to change distribution. **Decided 2026-11-03:** public download from a releases-only repository with an EULA, and a uv bootstrap instead of the Python prerequisite (D9 changed); PyPI stays out. See `docs/review/0.2.0-review-and-fixes.md`, items 3.1 to 3.4 and 3.9. |

### 2.3 Actions that stay with the owner

Each needs the owner's explicit say-so every time; approval of one does not cover the next.

- Pushing to the remote, opening or merging a pull request, creating a tag, creating a GitHub Release, uploading release assets.
- Starting the GitHub Linux CI run and the Azure macOS run (the CI policy: no cloud runs without the owner's OK).
- Downloading or running any third-party executable (the tunnel client, or anything the guides tell a reader to install).
- Everything that needs the real OpenAI tunnel, runtime key, ChatGPT workspace, a signed-in Claude Code, or a clean Windows user account.
- Deleting or editing a published release.

### 2.4 Guides

**D11. Guides live in `docs/guides/`, one file per task**, linked from the README's first screen and from the release notes **at the release tag** (so a link in the notes shows the guide as it was for that version). The README stays the reference; guides link to its tables instead of copying them.

**D12. One shape for every guide** (a test enforces it, WP4): *Goal and time*, *You need*, *Steps* (numbered, exact commands, one action per step), *You should see* (the expected text), *If it does not match* (a table keyed by what the reader sees), *Done when*, *Next*, and a header line "Verified with TaskWeave X, tunnel-client Y, on <date>".

**D13. Plain-words rule.** Write "Claude's coding agent" before "CLI", "readiness check" before "doctor"; never use "digest", "pre-release" or "repository" without a parenthetical the first time; never write a step that says "configure" without saying how. Guide 0 carries a short glossary. No screenshots in this version (they go stale with every UI change); guides quote the text on screen and show expected command output as text.

**D14. Guide 0 is blunt about the paths:** *start with Claude Desktop; the ChatGPT path ends in OpenAI's administration pages and a wait of up to 30 minutes, so do it only if you specifically need ChatGPT.* It also points readers who use another MCP client to the README's HTTP section. A "two ways to use it" framing would misstate the product, which has a generic HTTP transport.

**D15. Guide 6 (ChatGPT) is built as ordered sub-steps, each with its own *You should see*,** so it never becomes a second 300-line README. A guide whose numbered steps exceed about 25 is split. If guide 6's author hits its sub-step cap, split the guide before softening a step.

**D16. A guide test keeps the guides true** (WP4): links resolve, required sections exist, commands name real flags, tunnel-client subcommands appear in the verified-versions manifest, version statements are consistent, and the plain-words rules hold. It proves nothing about whether a guide works; run G does.

### 2.5 Verification and support

**D17. Every guide is followed literally on a clean machine before the final tag,** by a person who did not write it where possible. Each deviation is logged and fixed in the guide or the product.

**D18. The verification record** (`docs/release/0.2.0-verification.md`) captures, per run: who, the machine, the four versions that ran (the wheel, tunnel-client, Claude Code, the operating system), the steps, the result, deviations, and evidence with secrets removed. The verified-versions manifest and the README's "verified" paragraph are updated from it, field for field.

**D19. Support is a GitHub issue in this repository** while distribution is private. Guide 10 tells the reader what to attach (`taskweave doctor --json`, the tail of the stderr log, the guide step that failed) and what to remove first.

---

## Part 3. The shape of the release

```
Phase 0  Prepare           WP1 to WP7 built and merged (pull requests), guides drafted
Phase 1  Candidate         0.2.0rc1: automated gates, tag, pre-release
Phase 2  Real-world runs   A to I on a clean machine; fixes; rc2 if code changed
Phase 3  Final             version bump (+ allowed guide/README edits), gates, tag, release
Phase 4  After             verification record, memory, deferred list
```

Part 7 gives the dependency order. Part 6 gives the runs and their pass criteria.

---

## Part 4. Work packages

Every work package follows the repository conventions of part 5. "Acceptance" is what a reviewer checks; "Tests" is what must exist and pass. File names are the ones to create or change; appendix B says where the related code lives.

### WP1. `install.cmd` and clearer prerequisite messages

**Purpose.** A beginner who downloads the installer in a browser can run it by double-clicking, and learns in plain words what is missing before anything is installed.

**Depends on.** Nothing. Do it before WP2 (same files: see part 7).

**Files.** New `scripts/install.cmd`. Changes: `scripts/install.ps1` (messages only), `scripts/install.sh` (messages only), `scripts/taskweave_install.py` (messages, `claude_notes`), `tests/test_installer.py`, a new Windows-only test file `tests/test_install_cmd.py`, `scripts/check_dist.py` and `.github/workflows/ci.yml` only if they list installer files (check; update the lists so the new file is covered), README *Install*.

**Behavior.**

1. **First task: prove or disprove the wall (D6).** On Windows, copy `install.ps1` to a temp folder, add the mark with `Set-Content -Stream Zone.Identifier` (content `[ZoneTransfer]` and `ZoneId=3`), then run `powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File <copy>` and record whether it is refused. Record the result in the work package's pull request description. The test (below) pins the behavior either way.
2. `install.cmd`: `@echo off`; find `install.ps1` next to it with `%~dp0` (paths with spaces and parentheses must work); run `powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*`; forward every argument; keep the exit code; print one plain line when `install.ps1` is missing ("Download install.ps1 and taskweave_install.py from the same release page into this folder"); `pause` at the end so a double-click window does not vanish, skipped when the environment variable `TASKWEAVE_NO_PAUSE` is set (so tests and scripts can run it). ASCII only, CRLF line endings (as `taskweave-stdio.cmd` is generated).
3. **Prerequisite messages** (check-only, no installs): when Python 3.10+ is missing, say so, give `https://www.python.org/downloads/`, and add the Windows hint "tick *Add python.exe to PATH* in the installer, and if you use the Microsoft Store version of Python, see guide 1". When Claude Code is not found or not signed in (the existing `claude_notes`), say what to run to check (`claude --version`, and the one-line prompt from README checklist item 1) and where to get it. When `gh` is missing and no `--wheel` was given, end with the two-way instruction already in the installer, reworded to put "download the files in your browser" first. No traceback in any of these cases.
4. macOS and Linux: `install.sh` messages mirror the above; no `.command` file (D10).
5. **Local-wheel auto-detection** (without it the browser path of D5 does not exist: today, with no `--wheel` and no `--tag`, `run_install` goes straight to the `gh` download, so a beginner without `gh` would get the two-way instruction instead of an install, and the guide would have to make them type a version-specific file name). In `run_install`, when neither `--wheel` nor `--tag` is given, look in the folder that holds `taskweave_install.py` (the folder the beginner downloaded everything into; never the current directory, so the `-I` isolation and "run it from anywhere" behavior are unchanged) for files matching `WHEEL_NAME`:
   - **exactly one:** use it, print `Using the wheel found in this folder: <file name>`, and treat it as `--wheel` from there on (verification by WP2's checksum file works through this path with no extra code);
   - **more than one:** install nothing, list the names, and say "Several TaskWeave files are in this folder. Keep only the one you want and run this again, or pass the file with -Wheel";
   - **none:** today's behavior (the `gh` download of the latest release, or of `--tag`);
   - **a file that ends in `.whl` but does not match `WHEEL_NAME`** (browsers rename a repeated download to `name (1).whl`): ignored for selection, but named in a note when no wheel matched ("found X, which is not a TaskWeave file name; if it is the wheel, delete it and download it again");
   - an explicit `--wheel` or `--tag` always wins over a file in the folder, and nothing is ever downloaded when a local wheel is used.

**Acceptance.**

- Double-clicking `install.cmd` (or running it with arguments) behaves exactly like running `install.ps1` with the same arguments, including a folder name with a space, and returns the same exit code.
- **With the files from the release page in one folder and no arguments, double-clicking `install.cmd` installs that wheel.** No command is typed and no file name is known to the reader.
- The prerequisite messages name what is missing, a link, and the check command, in plain words, with no PowerShell or Python traceback.
- Nothing is installed, downloaded or modified by the new messages.

**Tests.**

- All platforms: exact-text test of `install.cmd` (ASCII, CRLF, the `%~dp0` call, `%*`, the `TASKWEAVE_NO_PAUSE` guard); message tests in `tests/test_installer.py` for each missing-prerequisite case (the existing tests show how `claude_notes` and `Find-Python` outcomes are simulated); auto-detection with a real temporary folder next to a copy of the installer module: one wheel (used, announced, no download attempted), two wheels (nothing installed, both named), none (the download path is called, with the fetch function replaced), `name (1).whl` ignored and named, an explicit `--wheel` winning, `--tag` winning (the download is called even though a wheel is present), and a file whose name merely resembles the pattern but fails `WHEEL_NAME` (a wrong prefix, a missing `py3-none-any`).
- Windows only (marked, runs locally per the CI policy): run `install.cmd` with `TASKWEAVE_NO_PAUSE=1` against a stub `install.ps1` that prints its arguments and exits with a chosen code, from a folder with a space in its name, and assert arguments, exit code and the missing-script message. Add the Zone.Identifier test from step 1 (it must not assume the machine's policy: set `-ExecutionPolicy RemoteSigned` explicitly on the control run; skip with a reason if the Zone.Identifier stream cannot be created, for example on a non-NTFS temp folder).

**Do not.** Do not change what the installer installs or where; do not add install-by-winget (D9); do not weaken the `-I` isolation of the Python call.

**Done when.** The tests pass on the three supported Pythons on Windows and on Linux and macOS (non-Windows tests), the README *Install* section leads with the browser path, and the pull request description states the Zone.Identifier result.

### WP2. `SHA256SUMS.txt`, produced and verified

**Purpose.** The browser and `-Wheel` paths get an integrity check without the user doing anything (D7).

**Depends on.** WP1 merged (same files).

**Files.** New `scripts/make_checksums.py`; changes to `scripts/taskweave_install.py` (verification), `tests/test_installer.py`, new `tests/test_checksums.py`, README *Install* and *Releasing*.

**Behavior.**

1. `scripts/make_checksums.py <file>...` writes `SHA256SUMS.txt` to the current folder (or `--output`), one line per file, **GNU format**: `<64 lowercase hex>␣␣<file name>`, LF line endings, names sorted, only the file's base name, no path. It refuses a directory, a missing file, a link, and two files with the same base name. Deterministic: the same inputs always give the same bytes.
2. Installer, in `run_install`, when `--wheel` is used (and `--sha256` is not): look for `SHA256SUMS.txt` in the wheel's folder. If present and it has a line for that wheel's base name: verify; **a mismatch is a hard error** with a plain message ("The file does not match the checksum published with the release. Download it again. Do not install it."), no install. If the file is present but has no line for the wheel: say so as a note and continue (as the existing "GitHub reports none" case does). If the file is absent: today's behavior. An explicit `--sha256` always wins and the sums file is then ignored. The `gh` path is unchanged (GitHub's digest).
3. Parsing is tolerant of what real tools write: GNU lines with one or two spaces or a `*` binary marker, BSD-style `SHA256 (name) = hex` lines, CRLF, a UTF-8 byte-order mark, blank lines and `#` comments, upper- or lowercase hex. Lines that do not parse are ignored; duplicate names with different hashes are an error (never guess which is right).
4. The README's *Releasing* step 7 gains the checksum file as an asset and lists it with the installer files; guide 2 explains it honestly (D7).

**Acceptance.** A wheel next to a correct file installs and prints `SHA-256 verified`; next to a wrong one, nothing installs and the message is the one above; the three absent-or-partial cases behave as in 2; the generator's output is byte-for-byte reproducible.

**Tests.** All platforms. Parser cases (each format above, malformed lines, duplicates, a name with a space, path separators in the name that must not match another file); installer cases through the existing test harness (verified, mismatch, present-without-line, absent, `--sha256` precedence); generator cases (sorted, deterministic, refusals, LF endings). Use real temporary files, no network.

**Do not.** Do not weaken the existing digest check; do not make an absent sums file an error; do not download anything.

### WP3. "Add to Claude Desktop" button

**Purpose.** Replace the hand-edited JSON with a safe, reversible, previewed write (D8). This is the largest package and writes to another application's configuration file, so its guardrails are part of the specification.

**Depends on.** Nothing (independent files). Its guide (4) depends on it.

**Files.** New `src/taskweave_mcp/claude_desktop.py` (pure logic and the file writer); changes to `src/taskweave_mcp/onboarding.py` or wherever the snippet values are produced today (appendix B), `src/taskweave_mcp/control.py` (routes), `src/taskweave_mcp/viewer_page.html` (wizard Connect step), `tests/test_claude_desktop.py` (new), `tests/test_onboarding.py` or the control tests as needed, README *Use with Claude Desktop*, `CLAUDE.md` *Current modules*.

**Where the config file is** (appendix A lists how this was observed):

| Platform | Candidate locations, in order |
|---|---|
| Windows | `%APPDATA%\Claude\claude_desktop_config.json`; and, for the Microsoft Store build, `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude\claude_desktop_config.json` |
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Linux | none: Claude Desktop is not an official Linux application; the button is hidden and the snippet stays |

On the maintainer's machine **both** Windows folders existed, but only the `%APPDATA%` one held a config file, and it had been modified the same day (the running app rewrites it). So the rule is: list the candidates that **exist as files**; if exactly one, use it; if more than one, show each with its modified date and make the user choose; if none, let the user paste a full path (it must be absolute and the file name must be `claude_desktop_config.json`), and say that Claude Desktop's own *Settings, Developer, Edit Config* opens the right file. Never create a configuration file in a folder that does not already have one.

**Behavior.**

1. **Entry.** Build `mcpServers.taskweave` server-side with the same content the wizard shows today (command: the absolute path of the installed `taskweave` command; args `["--transport", "stdio"]`; env `TASKWEAVE_WORKSPACE`, `TASKWEAVE_CLAUDE_BIN` and whatever else the current snippet sets). The page must display what the server returns, so the snippet and the button cannot drift; if the page currently builds the snippet in script, move that to Python and add a parity test.
2. **Routes** (all behind the control center's existing token, `Origin`, `Host` and JSON guards; the write route uses the write guard; none is exposed beyond loopback):
   - `GET /api/claude-desktop` returns candidates: path (display form), exists, size, modified time, and a boolean "has a TaskWeave entry". **Never file contents.**
   - `POST /api/claude-desktop/preview` with a chosen path: returns the entry that would be written, the status (`new`, `unchanged`, `different`), the **names** of the other servers (names only, capped), a plain description of the change, and `config_hash`, a hash of the file's bytes at preview time.
   - `POST /api/claude-desktop/apply` with the path, `config_hash`, `confirm: true`, and `replace: true` when the status was `different`.
3. **Writing, in this order, aborting on any failure with nothing changed:** read the file (cap 1 MB; refuse a link or a non-regular file; refuse invalid JSON or a top level that is not an object, and say the file was not touched); recompute the hash and **return 409 if it differs from `config_hash`** (the running app may have rewritten it between preview and apply: the user previews again); create a backup next to the file named `claude_desktop_config.json.taskweave-backup-<UTC timestamp>` (never overwrite an existing backup; refuse a link); write the new content to a temporary file **in the same folder**, flush it, and `os.replace` it over the original. Preserve every other key and the key order; if `mcpServers` is missing create it, if it is present but not an object refuse. Re-serialize with two-space indentation and `ensure_ascii=False`; the page tells the user the formatting may change and the backup keeps the original.
4. **`different` status** (an entry named `taskweave` already exists with other content): the preview shows the old and new `command` and `args` and the **names** of `env` keys, never values; applying needs `replace: true`; the backup makes it reversible.
5. **After applying**, the page says Claude Desktop must be quit completely (including from the system tray) and started again, and shows the backup's file name so the user can undo by hand. The guide repeats it.
6. **Secrets.** The file can contain other tools' environment values and tokens. No route response, log line, error message or test output may include any part of the file beyond what is listed above. Error messages for a malformed file say *where* in plain words, never quote content.

**Acceptance.** On a scratch config containing several servers, an existing unrelated key and a sentinel secret: preview then apply adds exactly one entry and changes nothing else (compare parsed JSON before and after); the backup equals the original bytes; a second apply reports `unchanged` and writes nothing; a changed file between preview and apply gives 409 and no write; an unreadable, invalid or oversized file is refused untouched; the sentinel appears in no response.

**Locked or busy file (the likeliest real failure).** The running Claude Desktop rewrites this file, and on Windows `os.replace` can fail with a permission error when another process holds the target open. If the replace (or any step after the backup was made) fails: delete the temporary file **and the backup created in this attempt**, leave the original untouched, and tell the user in plain words: "Claude Desktop may be running. Quit it completely, including from the system tray, and try again." It is an expected outcome with its own message, never an error box or a traceback, and the route answers 409 so the page offers *Try again* rather than a failure state.

**Tests.** All platforms (pure functions and routes against temp files; the Windows-versus-macOS candidate logic uses an injected environment and platform, not the real machine): `new`, `unchanged` and `different`; preserved unknown keys, order and unicode; an empty `mcpServers`; `mcpServers` of the wrong type; invalid JSON; a top-level array; oversize; links refused for the file, the backup and the folder; backup naming and no overwrite; atomicity (a failure injected between temp write and replace leaves the original intact and removes the temp file); a `PermissionError` injected at `os.replace` (original intact, no temp file, no new backup, the quit-Claude-Desktop message, status 409), and on Windows, if practical, a real file held open without sharing; the 409 race; candidate discovery (one, several, none, a folder without a file); the sentinel never in a response; route guard tests like the existing Connect routes (token, `Origin`, `Host`, JSON body, write guard); parity of the entry with what the wizard shows. Page: the inline-script guard, and a browser click-through on a scratch folder (never the real application folder) with a fake config holding a sentinel secret.

**Do not.** Do not read or write the real Claude Desktop folder in any test; do not create the config file when none exists; do not edit other servers' entries; do not add a dependency; do not restart or close Claude Desktop from the control center.

**Open decision for the owner (question 3, part 9):** whether this feature may write to another application's configuration at all. The package is written so it can be dropped without affecting the others (guide 4 then keeps the snippet).

### WP4. Guide checks (`tests/test_guides.py`)

**Purpose.** Keep the guides from drifting (D16). Written before the guides so the guides are written against it.

**Depends on.** Nothing. Guides (WP6) must satisfy it.

**Files.** New `tests/test_guides.py`; a small helper module under `tests/` if useful; no change to `src/`.

**Behavior.** The test runs on every platform and fails when:

1. a relative link between guides, or from a guide to a README heading anchor, does not resolve (anchors are computed with the same rules GitHub applies: lowercase, spaces to hyphens, punctuation dropped);
2. a guide lacks any section of D12, in order, or the "Verified with TaskWeave X, tunnel-client Y, on <date>" line (a regular expression; a guide that does not involve the tunnel client may write "tunnel-client: not used");
3. a fenced block that starts a `taskweave`, `taskweave-control` or `taskweave-viewer` command uses a subcommand or flag that the real parser does not list (derive the allowed set from `--help` output or the argument parsers, not a hand-kept list); a command typed by its full path after PowerShell's call operator (`& "...\taskweave.exe" ...`) is checked the same way;
4. a `tunnel-client` subcommand named in a guide does not appear in `verified_manifest.SURFACES` (match on the subcommand word, for example `init`, `doctor`, `dev proxy`, `profiles list`), turning the manifest into a drift check for guides 5 and 6;
5. the TaskWeave version in a "Verified with" line is newer than the package's own version, or a tunnel-client version there is not listed as verified in the manifest;
6. a plain-words rule of D13 is broken: the **instructional verb** `\bconfigure\b` (case-insensitive) appears outside a code block or a quoted error string, while "configuration", "config", Claude Desktop's own *Edit Config* label and any text inside backticks or quotation marks must pass (include fixtures for each so guide writers never fight the test); a guide exceeds its step budget (25 numbered steps; guide 6 may have up to 6 sub-steps of up to 12 each); guide 0 lacks the glossary heading;
7. the hygiene scan finds a personal path, tunnel ID or key-shaped string (the existing scan already covers `docs/`; this test only adds a clear message for `docs/guides/`);
8. any Markdown file git tracks contains a control character other than a newline (read as bytes, so a stray carriage return is not hidden), the usual sign that a backslash sequence such as `\t` in a Windows path became a real TAB;
9. a link in `docs/release/*.md` or `CHANGELOG.md` to a file of this repository (`https://github.com/.../blob/<tag>/<path>#<heading>`, or a relative link) names a file or heading that does not exist in the checkout.

**Acceptance and tests.** The test has its own tests: a deliberately broken sample guide for each rule fails with a message that names the rule and the line; the real guides pass once written. Keep the messages in plain words (a future writer fixes them without reading the test).

### WP5. `CHANGELOG.md` and release notes

**Purpose.** A reader can see what changed between 0.1.0 and 0.2.0, how to upgrade, and what is known to be unverified (D4).

**Depends on.** All code work packages merged (the list of pull requests must be complete).

**Files.** New `CHANGELOG.md`; new `docs/release/release-notes-0.2.0.md` (the text for `gh release create --notes-file`); README link.

**Behavior.** Build the list from merged pull requests since v0.1.0, for example `gh pr list --repo <owner>/<repo> --state merged --base main --search "merged:>=2026-10-30" --json number,title,mergedAt`, and read each description; do not summarize from memory. Group by what a user sees (Install, Setup, Claude Desktop, ChatGPT, Jobs and permissions, Fixes), then "Upgrading from 0.1.0" (re-run the installer; settings and jobs are kept; what to check), "Compatibility changes" (link the README section), "Known limits" (the ChatGPT path is Windows only; items verified and not verified, copied from the verification record once it exists), and "Files in this release" with the checksum file explained as in D7. The release notes link each guide at the tag.

**Acceptance.** Every merged pull request since v0.1.0 is accounted for (listed or intentionally omitted with a reason in the pull request description); no claim in the notes is stronger than the verification record.

### WP6. The guides (0 to 10)

**Purpose.** One short guide per task, in order, each saying what the reader should see (D11 to D15).

**Depends on.** WP1 to WP3 (their behavior is what guides 2 to 4 describe), WP4 (the test). Guides 0, 1, 5 and 9 can be started earlier. Guide 8's examples are verified by run G.

**Files.** New `docs/guides/00-start-here.md` through `docs/guides/10-when-something-is-wrong.md`, a `docs/guides/README.md` index, README link block near the top, `scripts/check_dist.py` only if it lists doc files it must see.

**Common shape.** D12. Windows first; macOS and Linux differences in a short clearly marked paragraph, not a parallel guide. Commands are exact and copy-ready; every command that can fail has its "If it does not match" row.

**Content each guide must have.**

| # | Guide | Must contain |
|---|---|---|
| 0 | **Start here** | What TaskWeave does in two paragraphs; the honest audience statement of 1.3; the blunt path advice of D14 and a decision tree (Claude Desktop, ChatGPT, other MCP clients with a pointer to the README HTTP section); what each path needs and how long it takes; the safety headline (read-only by default; what each permission mode allows); the **glossary** (Claude Code, agent, workspace, job, tunnel, runtime key, release, wheel, checksum, virtual environment); a map of the guides |
| 1 | **Before you install** | Python 3.10+ (the Microsoft Store Python and PATH traps), Claude Code installed **and signed in** with the one command that proves it, access to the repository, plain-ASCII folder paths (the launcher cannot hold other characters), the Windows download warning for unsigned files; every check is a command with its expected output |
| 2 | **Install TaskWeave** | Browser path first: the release page, which files to download into **one folder** (the wheel, the three installer files, `install.cmd` and `SHA256SUMS.txt`; only one wheel in it, and what to do when the browser renamed a repeated download), double-click `install.cmd` with nothing typed; what each line of the installer's output means, including `SHA-256 verified` and what it does and does not protect against (D7); `gh` path second; manual wheel install; running it twice; macOS and Linux with Terminal; what to do when it stops (the three missing-prerequisite cases) |
| 3 | **First-run setup** | The Setup page's four steps; each Health card and the fix for each failure; what the test task proves and costs (capped at a few cents); how to recover from a failed test |
| 4 | **Use TaskWeave in Claude Desktop** | The *Add to Claude Desktop* button flow (preview, confirm, backup name), quitting Claude Desktop completely and restarting, seeing the eight tools, a first prompt, how to undo with the backup; the hand-edit fallback for Linux or a refused file |
| 5 | **Prepare ChatGPT on OpenAI** | The tunnel and its ID, the runtime key (never an admin key), roles and the wait of up to 30 minutes, a plan that allows custom connectors, associating the tunnel with the workspace; a tick list; what no tool of ours can check |
| 6 | **Connect ChatGPT** | Ordered sub-steps (D15): launcher and proof; downloading and verifying the tunnel client, with the Windows warning explained; profile; start script and the key prompt in its own window; the readiness light; creating the connector in ChatGPT; the first job. Each sub-step has its own *You should see* and its failure rows from the Connect page's hints |
| 7 | **Your first real task** | A short linear tutorial that ends in a real result: one read-only job through Claude Desktop (and through ChatGPT if connected); finding the job in the control center's Jobs view and the files on disk |
| 8 | **Get real work done** | Starting and stopping each path; choosing a permission mode with a decision table and the ceiling; writing prompts that work; the job lifecycle and timeouts; threads and follow-ups; files back as artifacts; cost, model and effort; the viewer; safety habits; **five worked examples**, each with the exact prompt, the mode, and what to expect: summarize a repository, a read-only code review, a small edit in `read_write` on a throwaway branch, run the tests in `full_repository`, a research report with a CSV |
| 9 | **Update, move or remove** | Re-running the installer and what is kept; rolling back to a previous wheel; moving to another computer; removing the virtual environment, the settings file, the jobs folder, the tunnel profile folder and the Claude Desktop entry (with the backup) |
| 10 | **When something is wrong** | Symptom to layer to fix in the README's order (Claude's coding agent, server, transport and tunnel, client discovery, job lifecycle); what to collect for a GitHub issue (`taskweave doctor --json`, the tail of the stderr log, the guide step that failed) and what to remove first |

**Acceptance.** The WP4 test passes; each guide has been executed by its author as far as it needs no credentials (the commands and the expected text are real output); run G (part 6) has not found a step that needs outside knowledge.

### WP7. Release tooling: the artifact comparison and the candidate build

**Purpose.** Make the D2 gate mechanical and confirm the build accepts a candidate version.

**Depends on.** Nothing; needed before phase 1.

**Files.** New `scripts/compare_dists.py`, `tests/test_compare_dists.py`; the version bump to `0.2.0rc1` in `pyproject.toml` and `src/taskweave_mcp/__init__.py`; the README *Releasing* section.

**Behavior.**

1. `scripts/compare_dists.py <dist_a> <dist_b>`: each argument is a folder holding one wheel and one sdist. Unpack each archive in memory, compare member lists and member bytes, and print a plain report. Allowed differences, per D2: the version string (the wheel's `METADATA`, `RECORD`, the `.dist-info` folder name, the `__version__` line in `__init__.py`, `pyproject.toml`'s version line, and the sdist's `PKG-INFO` and top folder name); `README.md` (and the copy inside `METADATA`); files under `docs/guides/`. Anything else is a failure listing each difference (added, removed, changed, with sizes). Exit codes: 0 only allowed differences (printing them), 1 other differences, 2 usage error. The allow-list is data at the top of the file and the report says which allowance covered each difference.
2. Version bump to `0.2.0rc1` through a pull request; build once locally (`python -m build`, then `twine check` and `scripts/check_dist.py`) and record the result, confirming the build accepts a release-candidate version. If `check_dist.py` or `smoke_installed.py` rejects it, fix the script in this package.
3. README *Releasing* amendments: the tag form; `gh release create ... --prerelease` for candidates; the assets now include `install.cmd` and `SHA256SUMS.txt`; step 7 uses `scripts/make_checksums.py`; a new step "compare the final build with the last candidate with `scripts/compare_dists.py`" before tagging the final; the manual checklist gains the guide walkthrough as an item.

**Tests.** Build two small fake distributions in a temp folder (a zip and a tar.gz) and cover: identical; version-only difference; README difference; a `docs/guides/` file added, removed and changed; a source file changed (must fail); an extra file (must fail); a stale second wheel in a folder (must error); exit codes; a report that names each allowance; and **the shim package must stay version-neutral**: one deliberately failing fixture in which `claude_research_bridge/__init__.py` (or any `.dist-info` sibling other than the allowed ones) contains a literal version, which must fail the comparison (otherwise every future final build would silently need a new candidate), plus a repository test that the real shim assigns `_real.__version__` and holds no literal version.

**Release-asset completeness (pinned by a test).** Expected end state: one list of the release assets (the wheel, the sdist, `install.ps1`, `install.sh`, `taskweave_install.py`, `install.cmd`, `SHA256SUMS.txt`) lives in one place in `scripts/` (for example `scripts/release_assets.py`), and `tests/test_release_assets.py` fails when the README's `gh release create` command, the checksum generator's inputs, or the files present in `scripts/` disagree with it, so a later release cannot forget an asset. (Today neither `check_dist.py` nor the CI workflow mentions the installer files; WP1 and WP2 add theirs to this list as they land.)

**Acceptance.** The tool distinguishes the allowed changes from everything else on real archives (run it on a build of `main` against a build of a copy with only a README edit and a version bump, and against one with a source edit).

### WP8. Verification protocol and record template

**Purpose.** Phase 2 produces comparable, mechanical records (D17, D18).

**Depends on.** Nothing.

**Files.** New `docs/release/verification-template.md` (and later `docs/release/0.2.0-verification.md`, created from it during the runs); README *Manual end-to-end checklist* updated (new items: the guide walkthrough, the Claude Desktop button, `SHA256SUMS.txt`).

**Behavior.** The template holds, for each run in part 6: a header (run id, date, tester, machine description without personal paths), a versions table (wheel, tunnel-client, Claude Code, Claude Desktop, operating system), the steps taken referencing the guide and step numbers, the result for each pass criterion, a deviations table (step, what happened, cause, fix, where the fix landed), evidence (output with secrets removed), and the follow-up (fix pull request, new candidate or none). A closing table lists the manifest and README "verified" statements to update, one row per fact. Also a short **tester instruction page**: follow the guide literally; do not skip a step because it seems obvious; write down every moment of confusion; do not look at the repository's source; stop and report instead of improvising around a failure.

**Acceptance.** Someone who did not write the template can fill it in for run A without questions (checked when run A happens).

---

## Part 5. Repository conventions for an implementor

Read `README.md` (*Development*, *Releasing*, *Manual end-to-end checklist*) and `CLAUDE.md` first. The rules that cost previous work time:

**Process**

- **Merge commits only** (`gh pr merge N --merge`); never force-push; one pull request per work package, small commits.
- **CI policy:** GitHub Actions (Linux) and the Azure macOS pipeline run only when the owner starts them. The Windows tests run locally, on Python 3.12 for every update, and on 3.10 and 3.13 before merge, each in its own virtual environment with an editable install of the checkout under test. Post the results on the pull request with the exact commit tested.
- **Docs-only changes** go straight to `main` (pushed when the owner says so); anything that changes behavior goes through a pull request.
- **Update the docs in the same pull request as the behavior:** README, `CLAUDE.md` *Current modules*, and the relevant file under `docs/`.
- Commit messages and pull-request descriptions follow the existing ones (`git log`).

**Quality gates (run before every push)**

- `ruff check src tests scripts` (line length 120, target Python 3.10; CI runs it and it has failed a pull request before).
- The **hygiene test** (`tests/test_ci_workflow.py`) scans **committed** files, so untracked files pass locally and fail after the commit. Never write a literal tunnel ID (32 lowercase letters or digits after `tunnel_`; build a fake one at run time), a key-shaped string (build sentinels like `"sk-" + ...` only in a way that does not match the pattern), a personal path, or the scan's patterns spelled out. Run the hygiene test **after `git add` and before you push** (a staged new file is already tracked for the scan; an untracked one is not), and again after the commit.
- Tests must **pass on Linux and macOS too**: no Windows absolute-path assumptions, no reliance on the temp folder being under the home folder (the scrubbing helpers hide the home folder, which hid a bug on Windows once), no `sleep`-based timing. Windows-only tests are marked and run locally.
- **Never write into the real home folder or the real application folders in a test or a browser check.** Use temp folders and a scratch settings file; pass explicit folders. The stub tunnel client exits with an error when `--profile-dir` is missing for this reason.
- The inline page script (`src/taskweave_mcp/viewer_page.html`) has a guard test: no `//` inside strings, no apostrophes in strings, balanced quotes; it is parsed with Node in CI. Rewrite text rather than fight the guard.
- No new runtime dependency. Python 3.10 compatibility (no 3.11-only standard library features).

**Security rules that no work package may relax**

- The runtime API key is never typed into a page, stored, read, logged or relayed by TaskWeave; no route accepts one.
- The control center is never exposed through a tunnel; the only network requests it makes are to loopback, through a request helper that ignores proxy variables and does not follow redirects.
- The product never downloads or runs third-party executables on its own.
- Child processes get an environment without keys, tokens, `OPENAI_*` and `CONTROL_PLANE*`.
- Every write route sits behind the token, `Origin`, `Host` and JSON-body guards; results are rebuilt field by field, capped and redacted.

**Real-credential and outward-facing actions** are listed in section 2.3. When a step needs one, stop and ask; do not substitute.

---

## Part 6. How the release is proven

### 6.1 Automated gates (phases 1 and 3)

The existing *Releasing* steps 1 to 5, unchanged in substance: a Linux *Run workflow* run on `main` at the release commit; the Windows suites on 3.10, 3.12 and 3.13 with the commit recorded; the Azure macOS run on 3.10 and 3.13; a clean-clone build checked with `twine` and `scripts/check_dist.py`; the installed-wheel smoke test with the stub. For the final release, additionally `scripts/compare_dists.py` against the last candidate (D2) must exit 0.

### 6.2 Real-world runs (phase 2)

Run on a **clean Windows user account** with only Python, Claude Code (signed in) and, for run D onward, what the guides tell the tester to install, using **only the guides** and the candidate (`-Tag v0.2.0rc1`, or the browser path with the pre-release's files). The owner runs them; the implementor prepares the records and fixes what they find. Every run records versions (D18).

| Run | Covers | Needs | Pass criteria |
|---|---|---|---|
| **A** | Install, browser path: download the files into one folder, double-click `install.cmd` with **nothing typed** (the installer finds the wheel itself); `SHA256SUMS.txt` verified; control center opens. Also: two wheels in the folder (plain message, nothing installed) and a repeated download renamed `name (1).whl` (named in a note). Then the `gh` path with `-Tag`. Then a second run (nothing changes, settings kept), `-Wheel` without `gh`, and a missing-prerequisite case (clear message, no traceback). Checklist 13 | clean account, `gh` for the second part | the browser path installs with no typed argument and no file name known to the tester; `SHA-256 verified` on both paths; `doctor` result shown; second run changes nothing; no traceback anywhere; a deliberately wrong checksum file stops the install |
| **B** | Setup wizard with a real signed-in Claude Code: the test task reaches *Ready*; signed-out failure shows the CLI's own message and keeps the folder. Checklist 14 | signed-in Claude Code | test passes in under a minute; no `onboarding-test` folder remains; failure message is the CLI's own |
| **C** | Claude Desktop: *Add to Claude Desktop* on the real config (with a copy kept aside), restart, the eight tools appear, a first prompt works, the backup restores the original | Claude Desktop | the config differs from the backup by exactly the TaskWeave entry; tools listed; undo works; no secret from the config appears on screen or in logs |
| **D** | Connect with the real tunnel client: launcher proof, offline check, profile, start script with a real key, `/readyz`, wrong key fails at `run`, broken launcher stops the client. Checklist 15 and 16 | tunnel, runtime key, tunnel-client | each result as described in the checklist; the key appears nowhere on disk |
| **E** | ChatGPT: connector created, first job appears in the watcher, a read-only job completes, a cancel, a rejected `read_write`, a second turn in the same thread, a CSV fetched. Checklist 10 | ChatGPT workspace | as the checklist |
| **F** | `scripts/verify_permissions.py` and `scripts/verify_attachments.py` against the real CLI (a few cents; retry once on a transient sign-in refresh error and record it) | signed-in Claude Code | both print `PASS` |
| **G** | **Guide walkthrough:** guides 0 to 10 followed literally by a person who did not write them, with the stopwatch targets of 1.3 | a second person | no step needs outside knowledge; Claude Desktop path within the time target with zero typed commands; every deviation logged |
| **H** | macOS or Linux install and the Claude Desktop path, if a machine exists. Checklist 13 | a Mac or Linux machine | as A and C (Linux: snippet only) |
| **I** | Upgrade: from a real 0.1.0 install to the candidate, and later from the candidate to the final | a 0.1.0 install | settings and jobs kept; version changes; control center works |

**On failure:** fix (a pull request for code, a commit to `main` for docs), then a new candidate only if shipped files changed beyond the D2 allowance, then re-run the affected runs plus A. Update the verified-versions manifest and the README's verified paragraph from the record, including `/readyz` and a real `run`, which are untested on 0.0.19 today.

### 6.3 Final (phase 3) and after (phase 4)

Final: bump to `0.2.0` (plus the allowed guide and README edits), rebuild, repeat 6.1 including the comparison, tag `v0.2.0`, create the release (not a pre-release) with the archives, the three installer files, `install.cmd` and `SHA256SUMS.txt`, publish the notes with guide links at the tag, then run README *Releasing* step 8 with **no tag argument**: the only test of the real "latest" resolution. After: run I from the candidate to the final; commit the verification record; update memory and the status lines of related plans; list what was found and deferred.

---

## Part 7. Order and dependencies

```
WP1 (install.cmd, messages) ──► WP2 (SHA256SUMS)  ─┐
WP3 (Claude Desktop button) ───────────────────────┤
WP4 (guide checks) ──► WP6 (guides, drafted early) ┼──► candidate build (WP7 tooling, WP5 notes)
WP7 (compare tool, rc1 bump) ──────────────────────┤        │
WP8 (verification template) ───────────────────────┘        ▼
                                                    phase 2 runs ► fixes ► final
```

- **Concurrent:** WP1 and WP3 and WP4 and WP7 and WP8 touch different files and may be built at the same time by different people. **WP2 must follow WP1** (both change `taskweave_install.py` and `tests/test_installer.py`; two writers never touch the same files). Guides 0, 1, 5 and 9 can be drafted while code is in progress; guides 2 and 4 wait for their packages.
- **The guides are finished last** because they describe what the product does after WP1 to WP3 land.
- **Merge order of pull requests:** WP7's version bump merges **last** among code packages, so nothing is built from a half-finished tree.
- **Candidate build:** all code packages merged, guides drafted, WP4 green, the three automated gates passed.

---

## Part 8. Risks and mitigations

| Risk | Mitigation |
|---|---|
| A bad release cannot be fixed in place | Candidate first; the D2 gate; README's existing "if a release turns out to be bad" procedure |
| The installer's real download has never run | Run A, on a pre-release, before any user sees it |
| Browser-downloaded `install.ps1` is refused by Windows | `install.cmd` (D6), proven or disproven first in WP1 |
| SmartScreen or the "downloaded from the internet" prompt on `install.cmd` itself | Guide 1 and 2 name it and show the two clicks; run A records how it looks |
| Writing another application's config corrupts it or loses data | WP3: previews, backup, atomic write, hash check against the running app rewriting the file, refusal on anything unexpected, never contents; the feature can be dropped alone |
| The Claude Desktop config lives somewhere unexpected (the Store build) | Candidate discovery that prefers a file that exists, asks when there are several, and never creates one; the app's own *Edit Config* is the documented fallback |
| Claude Code signed out, or its sign-in refreshes mid-run (seen before) | Guide 1 proves sign-in first; the wizard shows the CLI's own message; runs B and F allow one recorded retry on that error |
| tunnel-client changes weekly (0.0.19 changed three things this project relies on) | Guides tell the reader to take the latest release and read the version note the page shows; the manifest and "Verified with" lines say what was tested; the guide test ties tunnel-client commands to the manifest |
| Windows path and console traps (non-ASCII paths, Store Python, `.cmd` shims) | Guide 1 states them before install, in the order a reader meets them |
| Guides too long or too technical | One-task rule, step budgets, glossary, plain-words test, run G with timing |
| A reader pastes a secret into a support issue | Guide 10 lists what to remove; the control center's own exports are already redacted |
| Real-credential runs are slow and cost money | Run F costs a few cents; no run uses a write mode outside a throwaway workspace |
| README edits after the candidate change the wheel | D2 allows exactly README and `docs/guides/`; `compare_dists.py` checks it |

---

## Part 9. Open questions

For the owner (decisions only the owner can make):

1. **Audience.** Are the readers only people the owner invites to the repository? Guide 0's wording assumes yes and promises no public path.
2. **Version.** Is 0.2.0 right, and is a pre-release candidate acceptable on a private repository (it is invisible to the installer's default lookup, verified in the installer's code)?
3. **The Claude Desktop button (WP3).** May TaskWeave write to another application's configuration file, with the guardrails above? If not, WP3 is dropped, guide 4 keeps the snippet, and the 30-minute and zero-typed-commands targets of 1.3 are relaxed for the Claude Desktop path.
4. **Who is the second reader for run G,** and can run H (macOS or Linux) happen?
5. **Support venue.** Is a GitHub issue in this repository acceptable (D19)?
6. **Guide location.** Repository only (the plan's assumption), or also a Help page inside the control center? The plan defers the second.

For the reviewer:

7. *Answered in review 3:* the set is complete once the local-wheel auto-detection of WP1 item 5 is in; split guide 6 before softening a step (D15).
8. *Answered in review 3:* keep the D2 allowance tight (README and `docs/guides/` only). Other documentation rarely changes on release day, and a looser allowance recreates the judgement call the comparison tool removes; if one must change after a candidate, a new candidate is the honest cost.
9. *Answered in review 3:* the trust boundaries are well marked (section 2.3 and part 5); the one addition is the hygiene-test sentence in part 5.
10. *Answered in review 4:* after the prerequisites, a reader without `gh` has nothing left to type or decide that the plan has not removed; the complete remaining list is in section 1.3.

---

## Part 10. Not in scope

PyPI or any public index; signed installers, winget, MSI, Homebrew; installing prerequisites on the user's behalf (D9); a Start-menu shortcut (D10); automatic updates; the ChatGPT tunnel on macOS or Linux; video and screenshots; translation; a Help page inside the control center; changing product behavior except as the work packages above specify or to fix what the runs find.

---

## Part 11. Revision history

- **Version 1** (draft): the release-candidate strategy and an eleven-guide set.
- **Review 1** (verified the plan's claims against the repository; approved). Adopted: `SHA256SUMS.txt` (D7); the carry-over principle (D2); tunnel-client commands in the guide test tied to the manifest (D16, WP4); the third transport as a pointer in guide 0 (D14); guide 6 as sub-steps (D15); the record format with four versions (D18); the rc-to-final upgrade in run I; the support venue (D19); recompute the commit count at adoption (1.1).
- **Review 2** (ease of use for a non-technical newcomer). Adopted: browser-first install (D5); jargon discipline and glossary (D13); blunt path advice (D14); the Claude Desktop button (D8, WP3); honest audience (1.3); check-only prerequisite messages (D9). Not adopted, with reasons: a `winget` prerequisite installer and a Start-menu shortcut (D9, D10).
- **Findings while revising** (not in either review): a browser download makes `install.ps1` refuse to run on a default Windows machine (D6); README and `docs/guides/` ship in the build, so "version string only" would force a new candidate for every guide fix (D2); on the maintainer's machine both Windows Claude Desktop locations exist and only one holds the config, and the running app rewrites it (WP3).
- **Review 3** (verified version 2's new claims against the code; approved for implementation with one blocking gap). Adopted: **local-wheel auto-detection** in the installer (WP1 item 5; the browser path did not actually exist without it, because `run_install` went straight to the `gh` download when no `--wheel` was given, and the guide would have forced a typed, version-specific file name); the locked-file case for the Claude Desktop write (WP3); the precise "configure" rule with its false-positive allowances (WP4); the shim version-neutrality fixture and the release-asset completeness pin (WP7); the answers to questions 7 to 9 (part 9); the hygiene-test sentence (part 5).
- **Review 4** (verified that `install.ps1` is the thin shim the auto-detection relies on and that a browser-renamed `name (1).whl` fails `WHEEL_NAME`; no objection). Adopted: the zero-typed-commands target is stated for Windows only (section 1.3); the last open reviewer question is closed by the explicit list of what a Windows reader still types or decides (section 1.3, part 9 question 10).
- **Version 2.2:** this document.

---

## Appendix A. Facts this plan relies on, and how to re-check them

| Fact | How to re-check |
|---|---|
| v0.1.0 is the only release; its assets are the wheel and the sdist; no installer files | `gh release list`; `gh release view v0.1.0 --json assets --jq '[.assets[].name]'` |
| About 83 commits and 30 source files since v0.1.0 | `git log --oneline v0.1.0..main \| wc -l`; `git diff --stat v0.1.0..main -- src` |
| The installer resolves the default release through `releases/latest` (never a pre-release) and `--tag` selects one | read `fetch_wheel` in `scripts/taskweave_install.py` (the endpoint is `repos/<repo>/releases/latest` or `.../releases/tags/<tag>`); GitHub's documentation defines "latest" as the newest non-draft, non-pre-release |
| `check_dist.py` compares versions as strings and only has a *required* sdist list, with `architecture` as a forbidden folder | read `scripts/check_dist.py` (`SDIST_REQUIRED`, `FORBIDDEN_PARTS`, the `__version__` check) |
| README is the wheel's long description; the sdist includes `/docs` except `docs/architecture/**` and `docs/prototype-notes.md` | `pyproject.toml` (`readme`, the sdist `include` and `exclude` lists) |
| The Setup wizard already shows a Claude Desktop snippet and tells the user to open *Settings, Developer, Edit Config* | search `viewer_page.html` for `claude_desktop_config` |
| Claude Desktop config locations: observed on the maintainer's machine, both `%APPDATA%\Claude` and a `Packages\Claude_*` folder exist; only `%APPDATA%\Claude\claude_desktop_config.json` holds a config, modified the same day | list the two folders (existence and dates only; never read the file) |
| Browser downloads carry a zone mark that the default `RemoteSigned` policy blocks for unsigned scripts | WP1's first task proves it |
| tunnel-client 0.0.19 facts (profile folder, `doctor` exit code, `dev proxy` output, exit policy) | `tunnel-pr-b-plan.md` section 3.1 and `verified_manifest.py` |
| `/readyz` and a real `run` are unverified on 0.0.19 | the manifest's `/readyz` row lists 0.0.17 and 0.0.18 only; a test pins it |

## Appendix B. Where the code is

| Area | Files |
|---|---|
| Installer | `scripts/install.ps1`, `scripts/install.sh`, `scripts/taskweave_install.py` (`fetch_wheel`, `verify_wheel`, `claude_notes`, `run_install`, `build_parser`), `tests/test_installer.py` |
| Build checks and smoke test | `scripts/check_dist.py`, `scripts/smoke_installed.py`, `pyproject.toml` |
| CI | `.github/workflows/ci.yml` (hygiene, lint, build, tests, smoke), `.azure/pipeline.yml`, `tests/test_ci_workflow.py` (hygiene test), `tests/test_azure_pipeline.py` |
| Setup wizard and test task | `src/taskweave_mcp/onboarding.py`, the wizard script in `src/taskweave_mcp/viewer_page.html`, `src/taskweave_mcp/control.py` (`/api/onboarding/*`) |
| Connect page and tunnel code | `src/taskweave_mcp/tunnel_setup.py`, `tunnel_checks.py`, `verified_manifest.py`, `tool_names.py`, `control.py` (`/api/connect/*`), `tests/fake_tunnel_client.py`, `tests/test_tunnel_*.py` |
| Control center guards | `src/taskweave_mcp/control.py` (`token_guard`, `write_guard`, `read_guard`) |
| Manual checklist and releasing procedure | `README.md` (*Manual end-to-end checklist*, *Releasing (maintainer)*) |
| Contributor rules | `CLAUDE.md`, this document's part 5 |
