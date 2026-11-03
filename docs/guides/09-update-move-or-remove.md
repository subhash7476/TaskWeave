# Update, move or remove

Verified with TaskWeave 0.2.0rc1, tunnel-client: not used, on 2026-11-03

## Goal and time

Keep TaskWeave healthy when a new release arrives, move it to another computer, or remove it without leaving secrets or stray jobs behind. About 10 minutes per task.

## You need

- The current TaskWeave install and its settings file.
- The release page for the version you want.
- The backup name the Claude Desktop button showed, if you used the button.
- A decision about whether you want to keep your jobs and settings.

## Steps

1. **Update on Windows.** Download the new wheel and the installer files from the new release into one folder, then double-click `install.cmd`. The installer keeps your settings file and jobs; a newer version upgrades the package in place.

2. **Update on macOS or Linux.** Download the new wheel and installer files into one folder, then run:

   ```bash
   sh install.sh
   ```

3. Check the version after the update. The installer does not add TaskWeave to `PATH`, so type the full path it printed at the end. With the default folders, in a new PowerShell window:

   ```powershell
   & "$env:LOCALAPPDATA\TaskWeave\venv\Scripts\taskweave.exe" --version
   ```

   On macOS and Linux: `~/taskweave/venv/bin/taskweave --version`.

4. Run the readiness check for your profile (`taskweave`, unless you chose another name):

   ```powershell
   & "$env:LOCALAPPDATA\TaskWeave\venv\Scripts\taskweave.exe" doctor --profile taskweave --json
   ```

   On macOS and Linux: `~/taskweave/venv/bin/taskweave doctor --profile taskweave --json`. Without `--profile`, doctor checks only environment variables and reports the workspace as missing.

5. **Roll back.** Download the previous release's wheel and installer files into a folder, then run the installer with that wheel. Your settings and jobs stay; the package goes back to the older version. Do not reuse a version number for a different file.

6. **Move to another computer.** Install fresh on the new computer. Copy the settings file and the jobs folder only if you need the history. Do not copy the virtual environment: it contains paths and binaries for the old computer. Reconnect Claude Desktop with the button, or add the snippet again.

7. **Remove the Claude Desktop entry.** Quit Claude Desktop, open the config file from **Settings, Developer, Edit Config**, and remove only the `taskweave` entry under `mcpServers`. If you used the button, the safest undo is to put back the backup it named. Start Claude Desktop again.

8. **Remove the tunnel profile (ChatGPT path).** In the control center's Connect page, remove the generated profile and start script, or delete the profile folder the page named. The runtime key is never stored there; if you saved it elsewhere, delete it too.

9. **Remove the jobs and settings.** Stop the control center and any tunnel client first (step 11 says how). Delete the jobs folder only if you no longer need the history. Delete the settings file only if you no longer need the profiles. The installer never deletes either for you.

10. **Remove the virtual environment.** Stop every TaskWeave process, then delete the virtual environment folder. On Windows the default is under `%LOCALAPPDATA%\TaskWeave`; on macOS and Linux it is `~/taskweave`. This removes the program, not your settings or jobs.

11. **Check nothing is left running.** The installer starts the control center in the background with no window, so closing its browser tab does not stop it. On Windows, open Task Manager, find `taskweave-control.exe` on the **Details** tab, right-click it and choose **End process tree**. On macOS and Linux, run `pkill -f taskweave-control`. If you started the control center yourself in a terminal, press Ctrl+C in that terminal instead. Then stop the tunnel client window. If a job was running, it is stopped when its server stops; a restart may mark it failed or re-attach it, depending on whether its process is still alive.

12. **Keep the release files you trust.** If you may need to roll back later, keep the wheel and installer files for the version you trust, plus `SHA256SUMS.txt`. Do not keep a runtime key in that folder.

## You should see

- The new version from the `--version` check in step 3.
- `doctor` reporting the same folders and settings as before.
- The Claude Desktop tools still listed after a restart.
- No `taskweave` entry left in the config after removal.
- No TaskWeave process, tunnel client or control center left running.
- The jobs folder and settings file either kept deliberately or deleted deliberately.

## If it does not match

| What you see | What to do |
|---|---|
| The installer says the existing settings file has no matching profile | Pass a profile name the file has, or add one in the control center. The installer never edits the settings file. |
| `The term 'taskweave' is not recognized` (Windows) or `command not found` (macOS, Linux) | The installer does not add TaskWeave to `PATH`. Type the full path, as in step 3. |
| The new version does not start | Roll back to the previous wheel with the installer; then report the failure with the doctor output from step 4. |
| Claude Desktop still shows the old tools | Quit it completely, including from the system tray, and start it again. |
| You cannot find the config file | Open **Settings, Developer, Edit Config**; the file it opens is the one the button uses. |
| The tunnel still connects after removal | The start script or tunnel client is still running. Stop its window and remove the generated script. |
| A job folder contains a secret | Do not publish it. Remove the file, rotate the secret if it was real, and report it. |
| You deleted the wrong folder | Restore from your backup. The installer does not keep a copy of your jobs or settings. |

## Done when

The version you intended is installed, the client still works after a restart, and anything you removed is gone without leaving a runtime key or a running process behind.

## Next

[When something is wrong](10-when-something-is-wrong.md)
