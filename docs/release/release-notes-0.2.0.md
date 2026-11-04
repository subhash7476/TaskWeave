# TaskWeave 0.2.0

An easier install, a Claude Desktop button, and user guides that take a new person from nothing to a real task.

TaskWeave is now a public download: the files are attached to this release on the public [TaskWeave releases page](https://github.com/subhash7476/taskweave-releases/releases), and no GitHub account or invite is needed. It is free to use under the [End User License Agreement](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/EULA.md), which the installer asks you to accept once. TaskWeave is not on PyPI.

## One download, one double-click

Download the one zip for your computer (`TaskWeave-0.2.0-windows-x64.zip`, `-macos-arm64`, `-macos-x64`, `-linux-x64` or `-linux-arm64`), extract it, and double-click `install.cmd` (Windows) or run `sh install.sh` (macOS, Linux). Windows on ARM has no zip in this release, because two dependencies have no Windows ARM64 build yet. The zip carries every dependency, so the install downloads nothing when a Python 3.10+ is present, and without one the installer sets up a private Python. The same files are also attached one by one: download the wheel, `install.ps1`, `taskweave_install.py`, `install.cmd`, `constraints.txt`, `EULA.md` and `SHA256SUMS.txt` into one folder, then double-click `install.cmd`. With only the three installer files, the installer downloads the rest itself over HTTPS and checks each file against GitHub's checksum. The installer finds the wheel itself and checks it against the checksum file. No command and no file name are typed. If Windows warns about the download, choose **More info**, then **Run anyway**.

`gh` remains the second path for people who already use it. macOS and Linux use one Terminal line with `sh install.sh`.

Full steps: [Install TaskWeave](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/02-install-taskweave.md)

## Claude Desktop without hand-editing JSON

The setup wizard's Connect step now has **Add to Claude Desktop**. It finds `claude_desktop_config.json`, shows a preview, keeps a byte-exact backup, and writes the entry atomically. It never shows other servers' values and never creates a missing config file. Quit Claude Desktop completely before applying.

Full steps: [Use TaskWeave in Claude Desktop](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/04-use-taskweave-in-claude-desktop.md)

## First-run setup

The Setup page now walks through folders, health checks, a capped test task, and connecting a client. The test proves that Claude Code and its sign-in work before you rely on a real job.

Full steps: [First-run setup](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/03-first-run-setup.md)

## ChatGPT through the OpenAI tunnel (Windows)

The Connect page generates the launcher proof, tunnel profile and start script, checks the tunnel client and `/readyz`, and watches for the first job. The runtime key is still entered only in the start script's own window; TaskWeave never stores it.

Start here: [Prepare ChatGPT on OpenAI](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/05-prepare-chatgpt-on-openai.md), then [Connect ChatGPT](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/06-connect-chatgpt.md).

## Jobs and permissions

Every job is read-only by default. `read_write` adds file creation and edits inside the workspace; `full_repository` adds a fixed allow-list of local git and test/build commands. The operator's ceiling rejects a mode above it before any job starts. `full_repository` is best effort, not a sandbox.

Other changes in this release: stable error codes, thread carry-over, read-only attachments, cancellation from the control center, the opt-in live tail, the Health section, read-only data folders, and provider-neutral result fields.

Read more: [Get real work done](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/08-get-real-work-done.md), [Permission modes](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/reference.md#permission-modes).

## Guides

Eleven short guides, one per task, linked from the README's first screen:

[Start here](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/00-start-here.md) ·
[Before you install](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/01-before-you-install.md) ·
[Install](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/02-install-taskweave.md) ·
[Setup](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/03-first-run-setup.md) ·
[Claude Desktop](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/04-use-taskweave-in-claude-desktop.md) ·
[ChatGPT preparation](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/05-prepare-chatgpt-on-openai.md) ·
[ChatGPT connection](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/06-connect-chatgpt.md) ·
[First real task](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/07-your-first-real-task.md) ·
[Real work](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/08-get-real-work-done.md) ·
[Update, move or remove](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/09-update-move-or-remove.md) ·
[When something is wrong](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/guides/10-when-something-is-wrong.md)

## Upgrading from 0.1.0

Re-run the installer with the new release's files. Your settings file and jobs are kept; a newer version upgrades the package in place. Run `taskweave doctor --json` and check `taskweave --version`. If you added the Claude Desktop entry by hand, you can keep it or use the new button, which keeps a backup. If you use ChatGPT, the Connect page can write the same launcher and start script as a fresh setup.

## Compatibility changes

See [Compatibility changes from the pre-release behavior](https://github.com/subhash7476/taskweave-releases/blob/v0.2.0/docs/reference.md#compatibility-changes-from-the-pre-release-behavior). The old `claude-research-bridge` names still work for now.

## Known limits

- The ChatGPT path is Windows-only.
- Claude Desktop is not an official Linux application; Linux uses the snippet.
- There is no PyPI package; the releases page is the one download.
- The installers are unsigned; Windows may show a download warning.
- The real-credential runs for this release are recorded in its verification record in the source repository. Anything not listed there is not claimed.

## Files

The six install bundles `TaskWeave-0.2.0-<system>.zip`, and separately `taskweave_mcp-0.2.0-py3-none-any.whl`, `install.ps1`, `install.sh`, `taskweave_install.py`, `install.cmd`, `constraints.txt`, `EULA.md` and `SHA256SUMS.txt`. The sdist is attached only to the release in the private source repository.

The checksum file protects against a wrong, partial or corrupted download. It does not protect against a malicious release: whoever can replace the wheel can replace the checksum file next to it.
