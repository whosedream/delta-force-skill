@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo Please run setup.cmd first.
  pause
  exit /b 1
)
powershell.exe -NoProfile -WindowStyle Hidden -Command ^
  "Start-Process -FilePath (Join-Path (Get-Location) '.venv\Scripts\pythonw.exe') -ArgumentList '-X utf8 control_panel.py --start-automation' -WorkingDirectory (Get-Location) -Verb RunAs"
