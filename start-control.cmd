@echo off
cd /d "%~dp0"
if exist "DeltaForceHelper.exe" (
  powershell.exe -NoProfile -WindowStyle Hidden -Command ^
    "Start-Process -FilePath (Join-Path (Get-Location) 'DeltaForceHelper.exe') -ArgumentList '--start-automation --ocr-provider dml' -WorkingDirectory (Get-Location) -Verb RunAs"
  exit /b 0
)
if not exist ".venv\Scripts\pythonw.exe" (
  echo First run: initializing Python 3.12 virtual environment via setup.ps1 ...
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
  if errorlevel 1 (
    echo Setup failed. Please install uv first: https://docs.astral.sh/uv/getting-started/installation/
    pause
    exit /b 1
  )
)
powershell.exe -NoProfile -WindowStyle Hidden -Command ^
  "Start-Process -FilePath (Join-Path (Get-Location) '.venv\Scripts\pythonw.exe') -ArgumentList '-X utf8 control_panel.py --start-automation --ocr-provider dml' -WorkingDirectory (Get-Location) -Verb RunAs"
