<#
.SYNOPSIS
    Install TaskWeave into its own virtual environment, check it, and open the control center.

.DESCRIPTION
    A thin shim: it finds a Python 3.10+ and runs taskweave_install.py, which must sit next to this
    file. That module does the work (download or take the release wheel, verify its SHA-256, create
    the venv, install, write a starter profile without overwriting settings, run `taskweave doctor`,
    open the control center). It does not start the MCP server or run a job.

    Without -Wheel or -Tag, the installer uses taskweave_mcp-*.whl in this file's folder when there is
    exactly one, and otherwise downloads the latest release over HTTPS from the public TaskWeave releases
    page (no GitHub account needed). With -Wheel, nothing is downloaded. It asks once for the licence
    agreement (EULA.md). `install.cmd` is the double-click wrapper for Explorer.

.PARAMETER Wheel
    Path to a taskweave_mcp-*.whl release wheel. Optional: without it the installer uses the wheel next
    to this file or downloads the latest release.

.PARAMETER Tag
    Release tag to download, for example v0.1.0. Default: the latest release.

.PARAMETER Root
    Folder for the virtual environment. Default: %LOCALAPPDATA%\TaskWeave.

.PARAMETER Workspace
    Folder the coding agent may work in. Default: %USERPROFILE%\TaskWeaveWorkspace.

.PARAMETER Profile
    Settings profile name. Default: taskweave.

.PARAMETER NoOpen
    Do not start and open the control center.

.PARAMETER AcceptEula
    Accept the End User License Agreement (EULA.md) without being asked, for unattended installs.

.PARAMETER Gh
    Download with the GitHub CLI instead of HTTPS (for a private repository; needs `gh auth login`).

.PARAMETER Repo
    The GitHub repository to download from (owner/name). Default: the public TaskWeave releases repository.

.EXAMPLE
    .\scripts\install.ps1

.EXAMPLE
    .\scripts\install.ps1 -Wheel .\taskweave_mcp-0.1.0-py3-none-any.whl
#>
param(
    [string]$Wheel,
    [string]$Tag,
    [string]$Root,
    [string]$Workspace,
    [string]$Profile,
    [switch]$NoOpen,
    [switch]$AcceptEula,
    [switch]$Gh,
    [string]$Repo
)

$ErrorActionPreference = "Stop"

function Find-Python {
    # Any Python 3.10 or newer works. Prefer the py launcher, then python on PATH; the check also
    # skips the Microsoft Store stub, which exits non-zero. Returns the command and its arguments.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"  # a native command's stderr must not abort the search
    try {
        $launcher = Get-Command py -ErrorAction SilentlyContinue
        if ($launcher) {
            foreach ($version in "3.13", "3.12", "3.11", "3.10") {
                & $launcher.Source "-$version" -c "import sys" 2>$null | Out-Null
                if ($LASTEXITCODE -eq 0) { return @($launcher.Source, "-$version") }
            }
        }
        foreach ($name in "python", "python3") {
            $command = Get-Command $name -ErrorAction SilentlyContinue
            if (-not $command) { continue }
            & $command.Source -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) { return @($command.Source) }
        }
        return $null
    } finally {
        $ErrorActionPreference = $previous
    }
}

$module = Join-Path $PSScriptRoot "taskweave_install.py"
if (-not (Test-Path -LiteralPath $module -PathType Leaf)) {
    [Console]::Error.WriteLine("install.ps1 needs taskweave_install.py in the same folder ($PSScriptRoot). Download install.ps1 and taskweave_install.py from the same release page into this folder.")
    exit 1
}

# @(...) keeps a single result an array: PowerShell unrolls a one-element array returned from a function
# into a bare string, and $found[0] would then be its first character.
$found = @(Find-Python)
if ($found.Count -eq 0 -or -not $found[0]) {
    [Console]::Error.WriteLine("Python 3.10 or newer was not found. Install it from https://www.python.org/downloads/, then run this again. On Windows, tick 'Add python.exe to PATH' in the installer. If you use the Microsoft Store version of Python, see the TaskWeave guide 'Before you install' (docs/guides/01-before-you-install.md).")
    exit 1
}
$pythonExe = $found[0]
$pythonArgs = @($found | Select-Object -Skip 1)

$forward = @()
if ($Wheel) { $forward += "--wheel", (Resolve-Path -LiteralPath $Wheel).Path }
if ($Tag) { $forward += "--tag", $Tag }
if ($Root) { $forward += "--root", $Root }
if ($Workspace) { $forward += "--workspace", $Workspace }
if ($Profile) { $forward += "--profile", $Profile }
if ($NoOpen) { $forward += "--no-open" }
if ($AcceptEula) { $forward += "--accept-eula" }
if ($Gh) { $forward += "--gh" }
if ($Repo) { $forward += "--repo", $Repo }

# -I: ignore the current folder and PYTHONPATH, so a stray file next to the shell cannot be imported.
& $pythonExe @pythonArgs -I $module @forward
exit $LASTEXITCODE
