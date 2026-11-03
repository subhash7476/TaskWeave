# TaskWeave

TaskWeave runs long tasks in the background with the Claude Code you already have signed in on your computer. Ask from Claude Desktop, ChatGPT or another MCP client, close the chat, and collect the finished report and files later. By default a job can only **read** the folder you choose.

**[Download the latest release](https://github.com/subhash7476/taskweave-releases/releases/latest)** · [User guides](docs/guides/README.md) · [Reference](docs/reference.md) · [Licence agreement](EULA.md) · [Changelog](CHANGELOG.md)

## Install

You need Claude Code installed and signed in ([Before you install](docs/guides/01-before-you-install.md) lists the checks). The installer does the rest. It asks you to accept the [licence agreement](EULA.md) first.

1. From the [latest release](https://github.com/subhash7476/taskweave-releases/releases/latest), download the one zip for your computer: `windows-x64` (most Windows PCs), `windows-arm64`, `macos-arm64` (Apple silicon), `macos-x64` (Intel Macs), `linux-x64` or `linux-arm64`.
2. Extract it (on Windows: right-click, **Extract All**).
3. In the extracted folder, double-click `install.cmd` (Windows), or run `sh install.sh` in Terminal (macOS, Linux).

No Python? The installer sets up a private one. The zip carries every dependency, so nothing else is downloaded when Python is already there.

The installer checks every download against the checksums GitHub publishes, installs TaskWeave in its own folder, and opens the setup page in your browser. Step by step: [Install TaskWeave](docs/guides/02-install-taskweave.md).

## What you can do with it

- Ask for a long research or review task from your AI client, and come back to a report instead of waiting for a reply.
- Keep follow-up questions together in threads, and get CSV, Markdown, JSON or diagram files back.
- Choose, per job, how much the agent may do: read only (the default), edit files, or run a fixed list of build and test commands, never more than you allow.
- See every job, its cost and its result in a local control center.

## Support

Report a problem as an [issue in this repository](https://github.com/subhash7476/taskweave-releases/issues). [When something is wrong](docs/guides/10-when-something-is-wrong.md) says what to include and what to remove first. Never post a key, token or tunnel ID.

TaskWeave is proprietary software, free to use under the [End User License Agreement](EULA.md). This repository holds its releases and documentation; the source code is not published here.
