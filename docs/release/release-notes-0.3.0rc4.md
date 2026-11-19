# TaskWeave 0.3.0rc4

The fourth release candidate for 0.3.0. The control center gets better at handing results on: download a job's files, read CSV files as tables, see Mermaid diagrams drawn, export a job as one HTML file to send to someone, and read the user guides on a new Help page. A client can also lower the cost cap for a single job. Everything from 0.3.0rc3 is included. This is a pre-release: a normal install or `taskweave update` does not pick it up.

## What's new

- **Help page.** A **Help** tab in the control center lists the user guides under **Guides**, grouped as Getting started, Connect a client, Getting work done, Upkeep and troubleshooting, and Reference. The guides ship with TaskWeave, so Help works offline and matches the version you installed.
- **Download files.** Each file a job returns has a **Download** button, and **Download all (zip)** saves every file of the job at once.
- **CSV as a table.** A CSV file opens as a table with a sticky header; **Raw** shows the text. Cells are plain text, so formulas are never evaluated.
- **Diagrams drawn.** A Mermaid diagram (`.mmd`) opens as a picture you can save as SVG or PNG. Drawing runs in a sandboxed frame with no network access.
- **Export HTML.** On a finished turn, **Export HTML** saves the report, tables and diagrams as one HTML file, with secrets redacted and nothing from the prompt or the job folder's paths. Read it before you send it, because anything Claude wrote into the report itself stays.
- **A cost cap per job.** Ask your client for "a $3 cap" and it can pass `max_cost_usd` to `start_task`. It can only lower the operator's cap, and the reply says which cap is in force and who set it.
- **A better hint for an unknown folder.** When a client passes part of a path as the folder, the error now names the working folder the path is in.

## Changes in behavior

- **`full_repository`: `git commit` needs a message option** (`-m` and its common forms, or exactly `git commit --amend --no-edit`). Other forms are denied, because `-F`, `--file` and `--template` can put any file on disk into a commit.
- **A lowered permission cap stops running jobs above it.** After a restart with a lower cap, a job still running in a higher mode is stopped and fails with `permission_mode_rejected`.

Also fixed: more git options that read files outside the workspace are denied in `full_repository`, one slow CLI start no longer fails every later job, and older jobs show the permission mode they run with. The full list is in the changelog.

## Known limits of this candidate

- The checks listed for the final 0.3.0, including the full release checklist with a real CLI and the ChatGPT tests over several days, are still to be run.
- Diagrams are not drawn in the Claude desktop app's built-in browser pane, which blocks the sandboxed frame; open the control center in Chrome or Edge.
- Windows on ARM still has no zip.

## Trying it

Download the zip for your computer from this release page and run the installer, or pass the tag to the installer you already have: `install.cmd -Tag v0.3.0rc4` on Windows, `sh install.sh --tag v0.3.0rc4` on macOS and Linux. `taskweave update --tag v0.3.0rc4` installs it over 0.2.1 or an earlier 0.3.0 candidate. Your settings and jobs are kept. Afterwards:

1. Coming from 0.2.1 or 0.3.0rc1: on the control center's Connect page, write the launcher again, so it reads folder changes from your settings.
2. Restart the control center and the tunnel client.
3. In ChatGPT, refresh the TaskWeave connector, so it sees `max_cost_usd`.

Working with files: [Get real work done](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc4/docs/guides/08-get-real-work-done.md), step 7, and [Artifacts and attachments](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc4/docs/reference.md#artifacts-and-attachments). Full list of changes: [CHANGELOG.md](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc4/CHANGELOG.md).
