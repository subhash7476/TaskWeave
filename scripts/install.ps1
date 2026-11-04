<#
.SYNOPSIS
    Install TaskWeave into its own virtual environment, check it, and open the control center.

.DESCRIPTION
    A thin shim: it finds a Python 3.10+ and runs taskweave_install.py, which must sit next to this
    file. Without one, it downloads Astral's uv (pinned by version and SHA-256, from PyPI) into the
    install folder, and uv installs a private Python there; PATH and the registry are not changed.
    The module does the work (download or take the release wheel, verify its SHA-256, create the
    venv, install, write a starter profile without overwriting settings, run `taskweave doctor`, open
    the control center). It does not start the MCP server or run a job.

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

.PARAMETER NoPath
    Do not put the taskweave commands on PATH.

.PARAMETER NoShortcuts
    Do not create the Start-menu shortcuts for the control center.

.PARAMETER SendReport
    Send the anonymous install report without asking (only when the release has a report endpoint).

.PARAMETER NoSendReport
    Never send the install report, and do not ask. It is still kept as install-report.json in the install folder.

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
    [string]$Repo,
    [switch]$NoPath,
    [switch]$NoShortcuts,
    [switch]$SendReport,
    [switch]$NoSendReport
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

# ---- no Python 3.10+: a private one through uv (values kept equal to taskweave_install.py UV_WHEELS)
# uv comes from PyPI, pinned by version and SHA-256. It installs Python 3.12 into the install folder,
# without touching PATH or the registry, so removing that folder removes it.
$UvVersion = "0.13.4"
$PrivatePythonVersion = "3.12"
$UvWheels = @{
    "windows-x64" = @("https://files.pythonhosted.org/packages/2f/b9/b526eab6c72eacc705a58378f6850fde046b28c86fed01bd42da61367c6b/uv-0.13.4-py3-none-win_amd64.whl", "b2ff80397273fff0e02c20eacae6882834c811827d6fc08f658db156fe754386")
    "windows-arm64" = @("https://files.pythonhosted.org/packages/7c/f7/4d5fa89d3d10ff6a84e547ef6e02c45b2f2d50e66682da778acf60db63f1/uv-0.13.4-py3-none-win_arm64.whl", "deffa5a4afdb48f3e44fb26e80377d256b330ddcad0373daff4b54f6162b43a4")
}

function Get-InstallRoot {
    if ($Root) { return $Root }
    $base = $env:LOCALAPPDATA
    if (-not $base) { $base = Join-Path $env:USERPROFILE "AppData\Local" }
    return (Join-Path $base "TaskWeave")
}

function Install-PrivatePython {
    # Returns the private python.exe; sets $script:BootstrapArgs for the installer's record.
    $arch = $env:PROCESSOR_ARCHITEW6432
    if (-not $arch) { $arch = $env:PROCESSOR_ARCHITECTURE }
    $key = if ($arch -eq "ARM64") { "windows-arm64" } else { "windows-x64" }
    $url = $UvWheels[$key][0]
    $expected = $UvWheels[$key][1]
    $installRoot = Get-InstallRoot
    $uvDir = Join-Path $installRoot "uv"
    $uv = Join-Path $uvDir "uv.exe"
    if (-not (Test-Path -LiteralPath $uv -PathType Leaf)) {
        [void][System.IO.Directory]::CreateDirectory($uvDir)
        $download = Join-Path $uvDir "uv-$UvVersion.whl"
        Write-Host "==> Python 3.10 or newer was not found. Downloading uv $UvVersion to install a private Python $PrivatePythonVersion for TaskWeave"
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $progress = $ProgressPreference
        $ProgressPreference = "SilentlyContinue"  # the progress bar makes Invoke-WebRequest very slow in 5.1
        try { Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $download } finally { $ProgressPreference = $progress }
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $download).Hash.ToLowerInvariant()
        if ($actual -ne $expected) {
            Remove-Item -LiteralPath $download -Force
            throw "the uv download does not match its pinned SHA-256 (expected $expected, found $actual); nothing was installed"
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [System.IO.Compression.ZipFile]::OpenRead($download)
        try {
            $entry = $zip.Entries | Where-Object { $_.FullName -eq "uv-$UvVersion.data/scripts/uv.exe" } | Select-Object -First 1
            if (-not $entry) { throw "uv.exe was not found in the download" }
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $uv, $true)
        } finally {
            $zip.Dispose()
            Remove-Item -LiteralPath $download -Force
        }
    }
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $installRoot "python"
    $env:UV_CACHE_DIR = Join-Path $installRoot "uv-cache"
    $env:UV_NO_CONFIG = "1"
    & $uv python install $PrivatePythonVersion --no-bin --no-registry
    if ($LASTEXITCODE -ne 0) { throw "uv could not install Python $PrivatePythonVersion (exit code $LASTEXITCODE)" }
    $privatePython = & $uv python find $PrivatePythonVersion --managed-python | Select-Object -Last 1
    if ($LASTEXITCODE -ne 0 -or -not $privatePython) { throw "uv installed Python $PrivatePythonVersion but could not find it" }
    $script:BootstrapArgs = @("--bootstrapped-uv", $uv, "--bootstrapped-python-dir", $env:UV_PYTHON_INSTALL_DIR)
    return $privatePython.Trim()
}

$module = Join-Path $PSScriptRoot "taskweave_install.py"
if (-not (Test-Path -LiteralPath $module -PathType Leaf)) {
    [Console]::Error.WriteLine("install.ps1 needs taskweave_install.py in the same folder ($PSScriptRoot). Download install.ps1 and taskweave_install.py from the same release page into this folder.")
    exit 1
}

# @(...) keeps a single result an array: PowerShell unrolls a one-element array returned from a function
# into a bare string, and $found[0] would then be its first character.
$found = @(Find-Python)
$script:BootstrapArgs = @()
if ($found.Count -eq 0 -or -not $found[0]) {
    try {
        $found = @(Install-PrivatePython)
    } catch {
        [Console]::Error.WriteLine("Python 3.10 or newer was not found, and a private Python could not be installed: $($_.Exception.Message). Install Python from https://www.python.org/downloads/, then run this again. On Windows, tick 'Add python.exe to PATH' in the installer. If you use the Microsoft Store version of Python, see the TaskWeave guide 'Before you install' (docs/guides/01-before-you-install.md).")
        exit 1
    }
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
if ($NoPath) { $forward += "--no-path" }
if ($NoShortcuts) { $forward += "--no-shortcuts" }
if ($SendReport) { $forward += "--send-report" }
if ($NoSendReport) { $forward += "--no-send-report" }

# -I: ignore the current folder and PYTHONPATH, so a stray file next to the shell cannot be imported.
$forward += $script:BootstrapArgs
& $pythonExe @pythonArgs -I $module @forward
exit $LASTEXITCODE
