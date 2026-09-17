@echo off
cd /d "%~dp0"
uv venv --python 3.12 .venv
if errorlevel 1 goto failed
uv pip sync --python .venv\Scripts\python.exe requirements.production.lock
if errorlevel 1 goto failed
if not exist config.json copy config.production.example.json config.json
if errorlevel 1 goto failed
echo Setup complete. Open start-control.cmd to configure the game.
pause
exit /b 0
:failed
echo Setup failed. Check the error above. uv must be installed.
pause
exit /b 1
