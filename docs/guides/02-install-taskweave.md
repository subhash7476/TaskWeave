# Install TaskWeave

Verified with TaskWeave 0.2.0rc1, tunnel-client: not used, on 2026-11-03

## Goal and time

Install TaskWeave into its own virtual environment and open the control center. About 10 minutes after the prerequisites in [Before you install](01-before-you-install.md).

## You need

- Python 3.10 or newer.
- A download folder with a plain ASCII path.
- The private repository's Releases page open in a browser.
- No GitHub CLI for the browser path. The `gh` path below is optional.

## Steps

1. Open the repository's **Releases** page and open the newest release. A release candidate is marked **Pre-release**; use one only when a guide tells you to.

2. Download these files into the **one folder** you created, not into different folders:

   - `taskweave_mcp-<version>-py3-none-any.whl` (the wheel; keep exactly one wheel in the folder)
   - `install.ps1`
   - `taskweave_install.py`
   - `install.cmd`
   - `SHA256SUMS.txt`

3. Double-click `install.cmd` in that folder. If Windows shows a protection warning, choose **More info**, then **Run anyway**. Nothing else is typed.

4. Read the installer output. It should say `Using the wheel found in this folder: ...`, then `SHA-256 verified`, then create the virtual environment, install the wheel, run `taskweave doctor`, and open the control center at `http://127.0.0.1:8765/#setup`.

5. Check the installed command. The installer does not add TaskWeave to `PATH`, so a plain `taskweave` is not found; type its full path, which the installer printed at the end under `Start the MCP server (stdio):`. With the default folders, open a new PowerShell window and run:

   ```powershell
   & "$env:LOCALAPPDATA\TaskWeave\venv\Scripts\taskweave.exe" --version
   ```

   You should see `taskweave` and the version you downloaded, for example `taskweave 0.2.0rc3`. If you chose another folder with `-Root`, use the path the installer printed. On macOS and Linux the command is `~/taskweave/venv/bin/taskweave --version`.

6. Run the installer once more with no arguments. It should reuse the virtual environment, keep your settings file, and report that the same version is already installed.

7. On macOS or Linux, download `install.sh`, `taskweave_install.py`, the wheel and `SHA256SUMS.txt` into one folder, open Terminal there, and run one line:

   ```bash
   sh install.sh
   ```

   A browser download loses the executable bit, which is why the line starts with `sh`. A double-click installer is Windows-only.

8. If you have the GitHub CLI signed in and prefer it, download the files with `gh` into an empty folder and run the installer there:

   ```powershell
   gh release download --repo subhash7476/TaskWeave --pattern "install.ps1" --pattern "taskweave_install.py" --pattern "install.cmd" --pattern "*.whl" --pattern "SHA256SUMS.txt"
   .\install.ps1
   ```

   Keep `SHA256SUMS.txt` in the command: without it the wheel is not checked. This downloads the latest full release. To install a candidate, put its tag right after `download`, for example `gh release download v0.2.0rc3 --repo subhash7476/TaskWeave` followed by the same `--pattern` options. On macOS and Linux, download `install.sh` instead of `install.ps1` and `install.cmd`, then run `sh install.sh`.

9. If you downloaded only the wheel, you can install it yourself after creating a virtual environment. Replace `X.Y.Z` with the version in the wheel's file name:

   ```powershell
   py -3.12 -m venv C:\TaskWeave\venv
   C:\TaskWeave\venv\Scripts\python.exe -m pip install C:\path\to\taskweave_mcp-X.Y.Z-py3-none-any.whl
   C:\TaskWeave\venv\Scripts\taskweave.exe --version
   ```

10. If the installer stops because Python is missing, read the message and install Python from <https://www.python.org/downloads/>. If it stops because `gh` is missing, use the browser download above; the `gh` path is optional.

## You should see

- `Using the wheel found in this folder: taskweave_mcp-<version>-py3-none-any.whl`
- `SHA-256 verified (...)` and `TaskWeave is installed.`
- The control center opens on the Setup page.
- The full-path `--version` check in step 5 prints the version.
- A second run changes nothing and keeps the settings file.

`SHA-256 verified` means the wheel matches the checksum file you downloaded next to it. It protects against a wrong, partial or corrupted download. It does not prove who published the release: whoever can replace the wheel can replace the checksum file next to it. Only when no wheel is in the folder and the installer downloads one itself with `gh` does it check the checksum GitHub reports instead.

## If it does not match

| What you see | What to do |
|---|---|
| `Several TaskWeave files are in this folder` | Delete the wheels you do not want, keep one, and run `install.cmd` again. |
| A note that a file `is not a TaskWeave file name` | The browser may have renamed a repeated download to `... (1).whl`. Delete it and download the wheel again. |
| `The file does not match the checksum published with the release` | Delete the wheel and `SHA256SUMS.txt`, download both again from the same release, and run `install.cmd` again. Do not install the file. |
| `Python 3.10 or newer was not found` | Install Python from python.org, tick **Add python.exe to PATH** on Windows, open a new window, and run the installer again. |
| `No TaskWeave wheel was found, and the GitHub CLI (gh) was not found` | Use the browser path above: download the wheel and the installer files into one folder, then run `install.cmd`. |
| `This file came from another computer` | For a file from this private repository, choose **More info**, then **Run anyway**. |
| `The term 'taskweave' is not recognized` (Windows) or `command not found` (macOS, Linux) | The installer does not add TaskWeave to `PATH`. Type the full path, as in step 5. |
| `no SHA-256 was available for this file, so it was not verified` | `SHA256SUMS.txt` is not next to the wheel. Download it from the same release into the same folder and run the installer again. |
| The installer opens a folder but not the control center | Start it by its full path: `& "$env:LOCALAPPDATA\TaskWeave\venv\Scripts\taskweave-control.exe" --setup` (macOS and Linux: `~/taskweave/venv/bin/taskweave-control --setup`). |
| macOS says `Permission denied` | Run `sh install.sh` from the folder; do not double-click the file. |

## Done when

The full-path `taskweave --version` check in step 5 prints the version you downloaded, and the control center's Setup page is open.

## Next

[First-run setup](03-first-run-setup.md)
