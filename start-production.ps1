param([switch]$Run, [switch]$Once, [string]$LogPath)
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$pythonExe = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$scriptArgs = @((Join-Path $PSScriptRoot 'production.py'))
if ($Run) { $scriptArgs += '--run' }
if ($Once) { $scriptArgs += '--once' }
if ($LogPath) {
    & $pythonExe @scriptArgs *> $LogPath
} else {
    & $pythonExe @scriptArgs
}
exit $LASTEXITCODE
