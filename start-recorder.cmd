@echo off
rem Double-click to start recording. Close the window or press Ctrl+C to stop.
rem The Python environment lives outside OneDrive so it is not synced.
cd /d "%~dp0"
set "UV_PROJECT_ENVIRONMENT=%LOCALAPPDATA%\stockLead\venv"
uv run --no-dev stocklead run
pause
