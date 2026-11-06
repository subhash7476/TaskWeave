# TaskWeave 0.3.0rc1

The first release candidate for 0.3.0. It lets a ChatGPT job wait for files you upload on the computer running TaskWeave, and it keeps every job's files in numbered folders. This is a pre-release: a normal install or `taskweave update` does not pick it up.

## What's new

- **Send files with a ChatGPT task.** ChatGPT cannot pass on a file you dropped into the chat. Ask it to start a read-only task that waits for your files: the job gets its ID at once with the new status `waiting_for_files`, and TaskWeave opens the control center at that job (starting it if needed). Click **Upload files**, choose or drop the files, and press **Upload and start**. TaskWeave checks the files again and starts the job straight away. Every open control center page shows a banner for each waiting job.
  - The same file types and limits as attachments: text, Markdown, CSV, PDF, PNG, JPEG, WebP and GIF; 10 files, 10 MiB each, 25 MiB in all by default. One upload per job.
  - A job that gets no files within 30 minutes (`TASKWEAVE_UPLOAD_WAIT_SECONDS`) ends `failed` with reason `upload_timeout`. `TASKWEAVE_OPEN_UPLOAD_PAGE=false` stops TaskWeave from opening the page; it never opens one in a container or a Linux session without a display.
  - Read-only jobs only. A waiting job can be cancelled from ChatGPT or the control center, and it keeps waiting across a restart.
- **Numbered files in each job folder.** Files sent with a prompt are saved in the job's `prompt-artifacts` folder, and files Claude returns in `reply-artifacts`, as `01.pdf`, `02.csv`, and so on. The names you and Claude gave are kept and shown everywhere as before; the new `stored_as` field says where a returned file is in the job folder. Job folders from 0.2.1 and earlier keep their `attachments` and `artifacts` folders and are still read.

## Known limits of this candidate

- The upload flow has not yet been tried through a real ChatGPT connection. Testing that is what this candidate is for.
- You must upload from the computer running TaskWeave: the file you gave ChatGPT does not travel.
- Windows on ARM still has no zip.

## Trying it

Download the zip for your computer from this release page and run the installer, or pass the tag to the installer you already have: `install.cmd -Tag v0.3.0rc1` on Windows, `sh install.sh --tag v0.3.0rc1` on macOS and Linux. `taskweave update --tag v0.3.0rc1` installs it over 0.2.1. Your settings and jobs are kept. Restart TaskWeave and the tunnel afterwards.

How the upload works, step by step: [Get real work done](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc1/docs/guides/08-get-real-work-done.md), step 8, and [Files you upload in the control center](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc1/docs/reference.md#files-you-upload-in-the-control-center). Full list of changes: [CHANGELOG.md](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc1/CHANGELOG.md).
