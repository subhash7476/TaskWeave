@echo off
rem Double-click this file to install TaskWeave. It runs install.ps1 next to it.
rem Set TASKWEAVE_NO_PAUSE=1 to skip the final pause (used by tests and scripts).
setlocal
if not exist "%~dp0install.ps1" (
    echo install.ps1 was not found in this folder.
    echo If you opened the TaskWeave zip without extracting it, close this window, right-click the zip,
    echo choose Extract All, and double-click install.cmd in the extracted folder.
    echo Otherwise download install.ps1 and taskweave_install.py from the same release page into this folder.
    set "TASKWEAVE_EXIT=1"
    goto :done
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set "TASKWEAVE_EXIT=%ERRORLEVEL%"
:done
if not defined TASKWEAVE_NO_PAUSE pause
exit /b %TASKWEAVE_EXIT%
