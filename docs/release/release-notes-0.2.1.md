# TaskWeave 0.2.1

A fix for jobs started from ChatGPT or Claude Desktop that ignored the working folder you set up in Settings.

## What was wrong

ChatGPT and Claude Desktop usually send only a prompt. TaskWeave then ran every such job in **read only** mode in the **workspace**, so a working folder you added in Settings (for example with Full Repository) was never used, the Jobs tab showed `read_only`, and a job that needed that folder could not read it. The **Permission cap** in Settings is only a ceiling for what a client may ask for; it never said what a job gets by default.

## What changed

- **Two new settings: Default permission mode and Default working folder.** They say what a job gets when the client asks for nothing. Choose a working folder and a mode, save, restart TaskWeave and the tunnel, and a prompt-only job runs there. A client that names a folder or a mode still gets exactly that, within your limits.
- **A default can never be above your limits.** If the default mode is higher than the permission cap or the default folder's own mode, TaskWeave refuses to start and says which setting to change.
- **The Connect launcher carries both settings.** After changing them, press **Write the launcher** again in Connect, then restart the tunnel.
- **A launcher that is out of date is reported.** The Connect launcher copies your settings when it is written. The first-job check now names what differs from your saved settings (workspace, data folders, working folders, permission cap, defaults) and tells you to write it again.
- `start_task` no longer tells clients that the mode defaults to `read_only` in its schema, because clients copy that default and it overrode yours. TaskWeave still uses `read_only` unless you set a default mode.

## Updating

Install 0.2.1 over 0.2.0 with `taskweave update`, or download the zip for your computer from this release page and run the installer again. Your settings and jobs are kept. Windows on ARM still has no zip in this release.
