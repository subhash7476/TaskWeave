# Release plan: TaskWeave 0.2.0 and the user guides

Status: plan for review, nothing built or published. Context: v0.1.0 (2026-10-30) is the only release. Since then 82 commits have landed on `main` (30 source files changed): the review follow-up stack (PRs 13 to 19) and the three-stage onboarding work (installer PR 22, setup wizard PR 23, ChatGPT connection PRs 24 to 26). The onboarding plan ([`onboarding-plan.md`](onboarding-plan.md)) and the tunnel plan ([`tunnel-step-plan.md`](tunnel-step-plan.md)) describe the product; this plan describes how it reaches a user and what the user reads.

## 1. Goal

A person who has never seen TaskWeave, with access to the private repository, goes from nothing to **real work done through Claude Desktop or ChatGPT** by following written guides alone, and every step of those guides has been followed for real on a clean machine before the release is published.

Two things are missing today, and they are separate:

1. **A real release that carries the new installer.** v0.1.0 predates `install.ps1`, `install.sh` and `taskweave_install.py`, so the README's "quick way" has nothing to download. The installer's download path, the wizard's real test task, and the Connect flow with a real tunnel have never been run against anything real (README checklist items 13 to 16).
2. **Guides.** The README is a complete reference, but it is one long document written for the maintainer's own verification, with the ChatGPT guide alone at about 300 lines. A beginner needs one short guide per task, in order, each saying what they should see.

## 2. What is in the release

Version **0.2.0**. A minor bump, because it adds commands (`taskweave run-test`, `taskweave --setup-check`, `taskweave-control --setup`), release files (the installer), and control-center pages (Setup, Connect), and changes compatibility notes the README already lists. Highlights for the notes, from the merged PRs:

- One-command installer for Windows, macOS and Linux (PR 22).
- First-run Setup page with a tool-free, cost-capped test task (PR 23).
- Connect page for ChatGPT: launcher generator and proof, tunnel-client check, tunnel profile, start script, readiness light, first-job watcher (PRs 24 to 26).
- Everything from the review follow-up stack (PRs 13 to 19), which the release notes must list from the PR titles, not from memory.

`CHANGELOG.md` does not exist; it is created with this release (0.2.0 and a short 0.1.0 entry).

## 3. Decisions

1. **A release candidate comes first: `0.2.0rc1`, published as a GitHub pre-release.** Reasons: the installer's download path and SHA-256 check can only be tested against a real release; the installer's "latest" lookup uses GitHub's `releases/latest`, which never returns a pre-release, so nobody is affected; a version number can never be reused, so a bad `0.2.0` would cost a number. The tag is `v` plus the package version (`v0.2.0rc1`) and the installer is run with `-Tag v0.2.0rc1`. `scripts/check_dist.py` compares the wheel's metadata version with `__version__` as strings, so a release-candidate version needs no code change there (to be confirmed in phase 0 by building one).
2. **The final `0.2.0` differs from the last candidate by the version string only.** The gate is a diff that shows nothing else. Anything else that changes means another candidate.
3. **The owner runs everything that needs real credentials; the assistant prepares, scripts and records.** That covers the tunnel, runtime key, ChatGPT workspace, a signed-in Claude Code, the clean Windows account, and every publish step (tag, release, assets). The assistant never handles the runtime key.
4. **Guides live in `docs/guides/`, one file per task**, linked from the README's top and from the release notes at the release tag (so a link in the notes always shows the guide as it was for that version). The README stays the reference; the guides do not duplicate its tables, they link to them.
5. **Every guide is followed literally on a clean machine before the final tag.** The person following it is not the person who wrote it where possible (the owner, or a colleague). Each deviation (a step that failed, was unclear, or showed different output) is logged and fixed in the guide or the product. Results are kept in `docs/release/0.2.0-verification.md`.
6. **No screenshots in the first version.** They go stale with every UI change. Guides quote the text the user will see on screen and show expected command output as text, which can also be checked by tests.
7. **Guides are checked by a cheap test** (see section 6) so links, commands and version statements cannot drift silently.
8. **Windows first, with macOS and Linux where they differ.** The installer and Claude Desktop path work on all three; the ChatGPT tunnel path is Windows only (the plan's existing limit) and the guides say so at the top.

## 4. The guide set

Each guide is one task a person can finish in one sitting. Each has the same shape: **Goal and time**, **You need**, **Steps** (numbered, exact commands, one action per step), **You should see** (the expected text), **If it does not match** (a small table keyed by what they see), **Done when**, **Next**. Plain words; a term is explained the first time it appears; no step says "configure" without saying how. A header line records "Verified with TaskWeave X, tunnel-client Y, on <date>".

| # | Guide | Reader's question | Covers | Built from |
|---|---|---|---|---|
| 0 | **Start here** | "What is this and which path do I take?" | What TaskWeave does in two paragraphs; the two ways to use it (Claude Desktop on this computer, or ChatGPT through a tunnel); what each needs and costs in time; a decision tree; the safety headline (it can only read by default); the map of the guides | README top, security section |
| 1 | **Before you install** | "Is my computer ready?" | Python 3.10+ (and the Microsoft Store Python and PATH traps), Claude Code installed and **signed in** (with the one command that proves it), the GitHub CLI signed in to an account that can see the repository, plain-ASCII folder paths (the launcher cannot hold other characters), disk and permissions | README requirements and install, onboarding plan |
| 2 | **Install TaskWeave** | "How do I get it on my computer?" | Download the installer from the release; run it; what each line of its output means; the SHA-256 line; the two-way instruction when `gh` is missing; installing from a wheel by hand; running it twice; upgrading; macOS and Linux differences | README install, installer help |
| 3 | **First-run setup** | "It opened a page. What do I do?" | The Setup page's four steps (folders, checks, test task, connect); what each Health card means and the fix for each failure; what the test task proves and what it costs (a few cents at most, capped) | wizard, README health and setup text |
| 4 | **Use TaskWeave in Claude Desktop** | "How do I use it from Claude?" | Adding the snippet to Claude Desktop's config, restarting it, seeing the eight tools, a first prompt, what a good result looks like | README Claude Desktop section |
| 5 | **Prepare ChatGPT on OpenAI** | "What do I set up on OpenAI's side?" | The tunnel and its ID, the runtime key (and why never an admin key), the roles and the 30-minute wait, a ChatGPT plan that allows custom connectors, associating the tunnel with the workspace; a checklist the reader can tick; what no tool of ours can check | tunnel plan section 2, README prerequisites |
| 6 | **Connect ChatGPT** | "How do I make ChatGPT reach my computer?" | The Connect page, step by step: launcher and proof, downloading and verifying the tunnel client, creating the profile, the start script and its key prompt, readiness, creating the connector in ChatGPT, the first job; each red result with its fix | Connect page, README Steps 1 to 5 |
| 7 | **Your first real task** | "Install is done. Show me it working." | A short tutorial that ends with a real result: one read-only job through Claude Desktop (and the same through ChatGPT if connected), then finding it in the control center's Jobs and in the files on disk | README Step 5, job lifecycle |
| 8 | **Get real work done** | "How do I use this every day?" | Starting and stopping each path; choosing a permission mode (`read_only`, `read_write`, `full_repository`) with a decision table and the ceiling; writing prompts that work; the job lifecycle (start, check, result, cancel) and timeouts; threads and follow-ups; files back as artifacts; cost, model and effort settings; the viewer; safety habits; five worked examples with the exact prompt and what to expect (summarize a repository, a read-only code review, a small edit with `read_write` on a throwaway branch, run the tests with `full_repository`, a research report with a CSV) | README sections on modes, threads, artifacts, prompts; `docs/permission-modes.md` |
| 9 | **Update, move or remove** | "How do I upgrade or uninstall?" | Re-running the installer, what is kept, rolling back to a previous wheel, moving to a new computer, removing the venv, the settings file, the jobs folder and the tunnel profile | installer behavior, README upgrade notes |
| 10 | **When something is wrong** | "It does not work." | Symptom to layer to fix, in the README's one-layer-at-a-time order (CLI, server, transport and tunnel, client discovery, job lifecycle); what to collect to ask for help (`taskweave doctor --json`, the stderr log) and what to remove before sharing | README troubleshooting |

Why two "doing" guides (7 and 8): 7 is a guided first success, short and linear; 8 is the reference people return to. Guides 5 and 6 are separate because the first is mostly the OpenAI Platform (no TaskWeave screen involved) and has a built-in wait.

## 5. Phases and gates

Nothing outward-facing happens without the owner's say-so each time: pushes, the tag, creating a release, uploading assets, any download of third-party software.

**Phase 0: preparation (assistant, no publishing).**
- Create `CHANGELOG.md`; write the release notes draft from the PR titles.
- Bump to `0.2.0rc1` in `pyproject.toml` and `__init__.py` (the existing rule: they must match) through a pull request; build once locally to confirm `check_dist.py` and `twine check` accept it.
- Decide and apply README changes: a prominent "Start here" link block to the guides; the install section's examples use the current tag; the manual checklist gains a "guide walkthrough" item (below) and drops anything the guides replace.
- Add the guide checks (section 6).

**Phase 1: guides (assistant drafts, owner and a second reader review).** Written against the real product, with every command run first by the assistant where it does not need credentials. Docs-only changes go to `main` as usual and are pushed on request.

**Phase 2: candidate build and automated gates.** The existing "Releasing" steps 1 to 5 in the README, unchanged: a Linux *Run workflow* run on `main` at the candidate commit; Windows suites on 3.10, 3.12 and 3.13 with the commit recorded; the Azure macOS run on 3.10 and 3.13; a clean-clone build checked with `twine` and `check_dist.py`; the installed-wheel smoke test with the stub. Then, with approval, tag `v0.2.0rc1` and create the **pre-release** with the two archives and the three installer files.

**Phase 3: real-world verification (owner runs, assistant guides and records).** On a clean Windows user account with only Python, `gh` and Claude Code installed, using only the guides and `-Tag v0.2.0rc1`:

| Run | Covers | Needs |
|---|---|---|
| A | Install via the real download path: SHA-256 line, doctor, control center opens; second run changes nothing; `-Wheel` without `gh`; neither (two-way instruction, no traceback) (checklist 13) | clean account, `gh` |
| B | Setup wizard with a real signed-in Claude Code: the test task reaches Ready; signed-out failure shows the CLI's own message and keeps the folder (14) | signed-in Claude Code |
| C | Claude Desktop path: snippet, restart, eight tools, first prompt (guide 4) | Claude Desktop |
| D | Connect with the real tunnel client: launcher proof, offline check, profile, start script with a real key, `/readyz`, wrong key fails at `run`, broken launcher stops the client (15, 16) | tunnel, runtime key |
| E | ChatGPT: connector created, the first job appears in the watcher, a read-only job completes, a cancel, a rejected `read_write`, a second turn in the same thread, a CSV fetched (10) | ChatGPT workspace |
| F | `scripts/verify_permissions.py` and `scripts/verify_attachments.py` against the real CLI (a few cents) | signed-in Claude Code |
| G | Guide walkthrough: guides 0 to 10 followed as written; each deviation logged | someone who did not write them |
| H | macOS or Linux install and Claude Desktop path, if a machine is available (13) | a Mac or Linux box |
| I | Upgrade from a real 0.1.0 install: settings and jobs kept | a 0.1.0 install |

Any failure produces a fix (a pull request for code, a main commit for docs), a new candidate (`rc2`), and a re-run of the affected runs plus run A. The manifest of tested tunnel-client versions and the README's verified paragraph are updated with what was actually run, including `/readyz` and a real `run`, which have never been exercised on 0.0.19.

**Phase 4: final.** Bump to `0.2.0` (version string only), rebuild, repeat the Phase 2 gates, tag `v0.2.0`, create the release (not a pre-release) with assets, publish the notes, and run README Releasing step 8 with **no tag argument**, which is the only test of the real "latest" resolution. Link each guide at the tag in the notes.

**Phase 5: after.** Record the verification results in `docs/release/0.2.0-verification.md`; update memory and the onboarding plan's status; list what was found and deferred.

## 6. Keeping the guides true

A test (`tests/test_guides.py`, runs everywhere) fails when:

- a link between guides, or from a guide to a README anchor, does not resolve;
- a guide lacks any of the required sections or the "Verified with" line;
- a command a guide tells the reader to run names a flag or subcommand that `taskweave --help` does not list (a small allow-list scan of fenced `taskweave` commands);
- the TaskWeave or tunnel-client version a guide says it was verified with is newer than the manifest or the package, or the guide mentions a version the manifest does not list as checked;
- the hygiene scan finds a personal path, a tunnel ID or a key-shaped string (the repository's existing scan already covers `docs/`).

This does not prove a guide works; the walkthrough does. It stops the cheapest rot.

## 7. Risks and mitigations

- **A bad release cannot be fixed in place.** Candidate first; final is version-string-only; the README's "if a release turns out to be bad" procedure stands.
- **The installer's real download has never run.** Phase 3, run A, on a pre-release, before any user sees it.
- **Claude Code is signed out or its sign-in refreshes mid-run** (seen in this project: a transient refresh error). Guide 1 includes the proving command; the wizard already shows the CLI's own message; run B and F allow one retry on that specific error and record it.
- **tunnel-client changes weekly** (0.0.19 changed three things this project relies on). Guides 5 and 6 tell the reader to download the latest release and read the version note the page shows; they do not promise a version. The manifest and the "Verified with" lines say what was tested.
- **Windows path and console traps** (non-ASCII paths, a Store Python that cannot see `%LOCALAPPDATA%`, `.cmd` shims). Guide 1 states them before install, in the order a reader hits them.
- **Guides that are right but too long.** The one-task rule is the control; a guide over about two screens of steps is split.
- **The reader pastes a secret into a support request.** Guide 10 names what to remove, and the control center's own exports are already redacted.
- **Real-credential runs are slow and cost money.** Run F costs a few cents; the wizard test and the first jobs a few more; no run uses a write mode outside a throwaway workspace.

## 8. Questions for the reviewer and the owner

1. **Audience.** Are the readers only people the owner invites to the repository, or could there be a public release later? It changes how much guide 0 explains about access and what "private distribution" means.
2. **Version.** 0.2.0 or something else? Is a pre-release candidate acceptable on a private repository (it is invisible to the installer's default lookup)?
3. **Guide location.** `docs/guides/` in the repository, read on GitHub, or also copied into the control center as a Help page? The plan assumes only the former.
4. **Who is the second reader** for the walkthrough in run G, and can run H (macOS or Linux) happen?
5. **Anything in the guide set that a first-time user would expect and is missing**, or a guide that should be merged or split.
6. **Support.** Where should guide 10 tell a reader to ask for help, and what should they send?

## 9. Not in scope

PyPI or any public index; signed installers, winget, MSI or Homebrew packaging; automatic updates; the ChatGPT tunnel on macOS or Linux; video or screenshots; translating the guides; changing product behavior except to fix what the walkthrough finds.

## 10. Revision history

- Draft for review. Nothing built, tagged or published.
