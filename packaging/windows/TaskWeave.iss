; TaskWeave setup program for Windows (review item 3.9). Build it on Windows with Inno Setup 6, then sign
; it, as described in docs/maintainers/releasing.md ("Signed Windows setup program"):
;
;   iscc /DVersion=X.Y.Z /DBundleDir=C:\path\to\TaskWeave-X.Y.Z packaging\windows\TaskWeave.iss
;   (add /DArch=arm64 /DSuffix=-arm64 for the windows-arm64 bundle)
;
; BundleDir is the extracted windows-x64 install bundle (scripts/make_bundle.py). The setup program shows
; the licence agreement, copies the bundle to a temporary folder, and runs install.ps1 there with
; -AcceptEula (the licence was accepted on the setup page). Files it writes itself carry no
; "downloaded from the internet" mark, so only the signed setup program is checked by SmartScreen.
; TaskWeave's own uninstaller (Settings, Apps) removes the installation; this program installs nothing
; of its own, so it creates no separate uninstaller.

#ifndef Version
  #error Pass /DVersion=X.Y.Z
#endif
#ifndef BundleDir
  #error Pass /DBundleDir=<the extracted TaskWeave-X.Y.Z windows bundle folder>
#endif
#ifndef Arch
  #define Arch "x64compatible"
#endif
#ifndef Suffix
  #define Suffix ""
#endif

[Setup]
AppId={{6E0D8B1E-3C1A-4A8E-9F35-7A0C2B9D4E21}
AppName=TaskWeave
AppVersion={#Version}
AppPublisher=TaskWeave
AppPublisherURL=https://github.com/subhash7476/taskweave-releases
DefaultDirName={localappdata}\TaskWeave
CreateAppDir=no
Uninstallable=no
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
LicenseFile={#BundleDir}\EULA.txt
OutputBaseFilename=TaskWeave-Setup-{#Version}{#Suffix}
OutputDir=.
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed={#Arch}

[Files]
Source: "{#BundleDir}\*"; DestDir: "{tmp}\TaskWeave-{#Version}"; Flags: recursesubdirs createallsubdirs deleteafterinstall

[Run]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; \
  Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{tmp}\TaskWeave-{#Version}\install.ps1"" -AcceptEula"; \
  WorkingDir: "{tmp}\TaskWeave-{#Version}"; \
  StatusMsg: "Installing TaskWeave (a window shows the installer's progress)..."; \
  Flags: waituntilterminated
