@echo off
rem Double-click to connect your own Telegram bot, so alerts reach your phone. It explains each step.
rem The token is saved only on this PC, outside OneDrive. Never paste it into a chat.
cd /d "%~dp0"
set "UV_PROJECT_ENVIRONMENT=%LOCALAPPDATA%\stockLead\venv"
uv run --no-dev --no-sync stocklead setup-telegram
pause
