<#
.SYNOPSIS
    Install TaskWeave into a dedicated virtual environment and run its first checks.

.DESCRIPTION
    Creates <Root>\venv, installs a release wheel, writes a starter settings profile
    (never overwriting an existing file), runs `taskweave doctor`, and prints the next
    command. It does not start the server, run a job or touch the network except to
    install the wheel's Python dependencies.

.PARAMETER Wheel
    Path to the taskweave_mcp-*.whl release wheel.

.PARAMETER Root
    Folder for the virtual environment and settings. Default: %LOCALAPPDATA%\TaskWeave.

.PARAMETER Workspace
    Folder the coding agent may work in. Default: %USERPROFILE%\TaskWeaveWorkspace.

.PARAMETER Profile
    Settings profile name. Default: taskweave.

.EXAMPLE
    .\scripts\install.ps1 -Wheel .\dist\taskweave_mcp-0.1.0-py3-none-any.whl
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$Wheel,
    [string]$Root = (Join-Path $env:LOCALAPPDATA "TaskWeave"),
    [string]$Workspace = (Join-Path $env:USERPROFILE "TaskWeaveWorkspace"),
    [string]$Profile = "taskweave"
)

$ErrorActionPreference = "Stop"

function Write-Step([string]$Text) {
    Write-Host ""
    Write-Host "==> $Text"
}

function ConvertTo-TomlLiteral([string]$Value) {
    # TOML literal strings need no backslash escaping; only a single quote is doubled.
    return "'" + $Value.Replace("'", "''") + "'"
}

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

$wheelPath = (Resolve-Path -LiteralPath $Wheel).Path
if (-not (Test-Path -LiteralPath $wheelPath -PathType Leaf)) {
    throw "Not a wheel file: $wheelPath"
}

Write-Step "Creating folders"
New-Item -ItemType Directory -Force -Path $Root | Out-Null
New-Item -ItemType Directory -Force -Path $Workspace | Out-Null
$starter = Join-Path $Workspace "README.txt"
if (-not (Test-Path -LiteralPath $starter)) {
    $starterText = "This folder is the TaskWeave workspace.`r`nThe coding agent can read and edit files here.`r`n"
    [System.IO.File]::WriteAllText($starter, $starterText, (New-Object System.Text.UTF8Encoding($false)))
}

$venv = Join-Path $Root "venv"
if (-not (Test-Path -LiteralPath $venv)) {
    Write-Step "Creating the virtual environment in $venv"
    $found = Find-Python
    if (-not $found) {
        throw "Python 3.10 or newer was not found. Install it, then run this script again."
    }
    $pythonExe = $found[0]
    $pythonArgs = @($found | Select-Object -Skip 1)
    & $pythonExe @pythonArgs -m venv $venv
    if ($LASTEXITCODE -ne 0) {
        throw "Creating the virtual environment failed with exit code $LASTEXITCODE."
    }
}

$venvPython = Join-Path $venv "Scripts\python.exe"
$taskweave = Join-Path $venv "Scripts\taskweave.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    throw "The virtual environment is incomplete (no $venvPython). Remove $venv and run this script again."
}

Write-Step "Installing the TaskWeave wheel"
& $venvPython -m pip install --upgrade pip | Out-Host
if ($LASTEXITCODE -ne 0) {
    Write-Host "Could not upgrade pip (exit code $LASTEXITCODE); continuing with the installed version." -ForegroundColor Yellow
}
& $venvPython -m pip install $wheelPath | Out-Host
if ($LASTEXITCODE -ne 0) {
    throw "pip install failed with exit code $LASTEXITCODE."
}

$settingsPath = (& $venvPython -c "from taskweave_mcp.settings import default_settings_path; print(default_settings_path())").Trim()
if (-not $settingsPath) {
    throw "Could not determine the settings file path."
}
$settingsDir = Split-Path -Parent $settingsPath
New-Item -ItemType Directory -Force -Path $settingsDir | Out-Null

if (Test-Path -LiteralPath $settingsPath) {
    Write-Step "Keeping the existing settings file: $settingsPath"
} else {
    Write-Step "Writing a starter profile '$Profile' to $settingsPath"
    $toml = @"
# TaskWeave starter profile written by scripts/install.ps1.
# Edit these values, or use the control center (taskweave-control).
[profiles.$Profile]
root = $(ConvertTo-TomlLiteral $Root)
workspace = $(ConvertTo-TomlLiteral $Workspace)
jobs_dir = 'jobs'
claude_bin = ''
"@
    # Write without a BOM: Windows PowerShell 5's -Encoding UTF8 adds one, and TOML must not see it.
    [System.IO.File]::WriteAllText(
        $settingsPath, $toml, (New-Object System.Text.UTF8Encoding($false))
    )
}

Write-Step "Running taskweave doctor"
& $taskweave doctor --profile $Profile --config $settingsPath
$doctorExit = $LASTEXITCODE
if ($doctorExit -ne 0) {
    Write-Host ""
    Write-Host "doctor reported a problem (exit code $doctorExit). Fix it, then run:" -ForegroundColor Yellow
    Write-Host "  & '$taskweave' doctor --profile $Profile --config '$settingsPath'"
    exit $doctorExit
}

Write-Host ""
Write-Host "TaskWeave is installed." -ForegroundColor Green
Write-Host "Settings file: $settingsPath"
Write-Host "Start the MCP server (stdio):"
Write-Host "  & '$taskweave' --profile $Profile --config '$settingsPath'"
Write-Host "Or open the control center:"
Write-Host "  & (Join-Path '$venv' 'Scripts\taskweave-control.exe') --config '$settingsPath'"
