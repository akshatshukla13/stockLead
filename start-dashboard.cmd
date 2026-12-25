@echo off
rem Double-click to open the dashboard in your browser. Close this window to stop it.
rem The recorder (start-recorder.cmd) must be running for the page to stay up to date.
cd /d "%~dp0"
set "UV_PROJECT_ENVIRONMENT=%LOCALAPPDATA%\stockLead\venv"
uv run --no-dev stocklead dashboard
pause
