@echo off
rem TaskWeave stdio launcher for MCP clients that start a command (such as the OpenAI tunnel client).
rem Print NOTHING to stdout in this file: stdout carries the MCP protocol.
rem Copy this file into the folder that holds your TaskWeave venv, then adapt the values below.
setlocal
set "ROOT=%~dp0"

rem The only folder Claude works in. It must already exist. Use a disposable folder for the first test.
set "TASKWEAVE_WORKSPACE=%ROOT%workspace"
rem Job folders (prompts, reports, metadata). Created if missing. Must not be inside the workspace.
set "TASKWEAVE_JOBS_DIR=%ROOT%jobs"
rem Uncomment and set when claude.exe is not on the PATH this launcher sees. Use the native claude.exe, not a .cmd shim.
rem set "TASKWEAVE_CLAUDE_BIN=C:\path\to\claude.exe"
rem Highest mode any caller may request: read_only, read_write or full_repository. Start with read_only.
set "TASKWEAVE_MAX_PERMISSION_MODE=read_only"
set "TASKWEAVE_MAX_CONCURRENT=1"
set "TASKWEAVE_JOB_TIMEOUT_SECONDS=1800"

rem Startup errors and warnings (stderr) are appended to a log file next to this launcher.
"%ROOT%venv\Scripts\taskweave.exe" --transport stdio %* 2>>"%ROOT%taskweave-stderr.log"
exit /b %ERRORLEVEL%
