@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" exit /b 1
powershell.exe -NoProfile -WindowStyle Hidden -Command ^
  "Start-Process -FilePath (Join-Path (Get-Location) '.venv\Scripts\pythonw.exe') -ArgumentList '-X utf8 control_panel.py --e2e-test' -WorkingDirectory (Get-Location) -Verb RunAs"
