# TaskWeave 0.3.0rc2

The second release candidate for 0.3.0. It lets a job reach the right working folder when the chat client sends only a prompt, and makes working with several repositories at once a one-time setup. Everything from 0.3.0rc1 is included. This is a pre-release: a normal install or `taskweave update` does not pick it up.

## What's new

- **Pick the folder in the prompt.** Put `#` and a working folder's name in your request, for example "#nifty list the files", or write the folder's full path. TaskWeave runs the job in that folder even when ChatGPT passes only the prompt. The order is: the client's `folder` choice, a `#name` tag, a follow-up's thread, a folder path, then the default folder. Only folders you listed in Settings can be picked. A request that names two folders is refused with `folder_ambiguous`, and a tag that disagrees with the client's choice with `folder_conflict`. A folder's bare name in ordinary text never picks it. To switch this off, set *Folder from the prompt* to *Only the client's folder choice* in Settings.
- **Every response says where the job runs.** `folder` and `folder_source` (why that folder) appear in every start, status and result response, with the list of folders the job could have used and `warnings` when the prompt names a path the job cannot reach. A follow-up in a thread stays in the thread's folder; one that names another folder is refused with `thread_folder_mismatch`.
- **Folder changes apply to the next job.** With the Connect page's launcher (written again with this version), working folders, their aliases and descriptions, the default folder and mode, and folder routing are read from your settings before each job: no new launcher and no tunnel restart after a change. Health shows which settings file the running server reads and warns when it reads an old copy, which happens when the tunnel client is started from the Microsoft Store version of PowerShell.
- **Folder groups.** Add a parent folder once under *Folder groups* in Settings (optionally only subfolders that are git repositories), and each subfolder becomes a working folder named after it, including repositories you clone later.
- **Aliases, descriptions and ChatGPT instructions.** Give a folder other names and a short description. Settings shows a **Copy ChatGPT instructions** text that names your folders and how to tag them, for ChatGPT's custom or project instructions. It never includes paths.
- **One writing job per folder.** Two jobs that can write never run in the same folder at once; read-only jobs run alongside. A waiting job's `queued_reason` says why it waits. To run jobs in different folders side by side, raise *Jobs at a time* above 1.
- When no permission mode is asked for, the default mode is now lowered to fit the chosen folder instead of the job being refused.

## Known limits of this candidate

- Folder routing has not yet been tried through a real ChatGPT connection, and neither has the upload flow from 0.3.0rc1. Testing them is what this candidate is for.
- Windows on ARM still has no zip.

## Trying it

Download the zip for your computer from this release page and run the installer, or pass the tag to the installer you already have: `install.cmd -Tag v0.3.0rc2` on Windows, `sh install.sh --tag v0.3.0rc2` on macOS and Linux. `taskweave update --tag v0.3.0rc2` installs it over 0.2.1 or 0.3.0rc1. Your settings and jobs are kept. Afterwards:

1. On the control center's Connect page, write the launcher again, so it reads folder changes from your settings.
2. Restart the tunnel client.
3. In ChatGPT, refresh the TaskWeave connector, so it sees the new tool descriptions.

How folders work, step by step: [Get real work done](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc2/docs/guides/08-get-real-work-done.md), step 6, and [Working folders](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc2/docs/reference.md#working-folders). Full list of changes: [CHANGELOG.md](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc2/CHANGELOG.md).
