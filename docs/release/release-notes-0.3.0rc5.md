# TaskWeave 0.3.0rc5

The fifth release candidate for 0.3.0. It fixes two problems found while testing 0.3.0rc4 and changes nothing else. Everything from 0.3.0rc4 is included. This is a pre-release: a normal install or `taskweave update` does not pick it up.

## Fixed

- **Uninstalling on Windows removes TaskWeave's own Python too.** When the installer had downloaded a private Python, `taskweave uninstall` and **Settings, Apps, Uninstall** left that `python` folder in the install folder. Updating to this candidate also updates the uninstaller kept in the install folder, so a later uninstall removes everything except your settings, jobs and workspace. If an older uninstall already left the folder behind, delete it by hand.
- **"Codex CLI", not "Codex CLI CLI".** The Settings page, the Health page and error messages no longer repeat "CLI" for a provider whose name already ends in it.

## Known limits of this candidate

- The checks listed for the final 0.3.0, including the ChatGPT tests over several days, an install on a clean account and the Claude Desktop checks, are still to be run.
- Diagrams are not drawn in the Claude desktop app's built-in browser pane, which blocks the sandboxed frame; open the control center in Chrome or Edge.
- Windows on ARM still has no zip.

## Trying it

Download the zip for your computer from this release page and run the installer, or pass the tag to the installer you already have: `install.cmd -Tag v0.3.0rc5` on Windows, `sh install.sh --tag v0.3.0rc5` on macOS and Linux. `taskweave update --tag v0.3.0rc5` installs it over 0.2.1 or an earlier 0.3.0 candidate. Your settings and jobs are kept. Afterwards, restart the control center and the tunnel client. Coming from 0.3.0rc3 or older, also read the [0.3.0rc4 notes](https://github.com/subhash7476/taskweave-releases/releases/tag/v0.3.0rc4).

Full list of changes: [CHANGELOG.md](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc5/CHANGELOG.md).
