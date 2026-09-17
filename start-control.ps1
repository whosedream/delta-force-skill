param(
    [ValidateSet('gui', 'launch', 'check', 'sale-preview', 'sale-test')]
    [string]$Action = 'gui',
    [string]$LogPath
)
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Set-Location -LiteralPath $PSScriptRoot
$pythonExe = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonExe)) { throw '请先运行 setup.ps1 安装 Python 环境。' }
$scriptArgs = switch ($Action) {
    'gui' { @('-X', 'utf8', 'control_panel.py') }
    'launch' { @('-X', 'utf8', '-m', 'scripts.desktop_runtime', 'launch') }
    'check' { @('-X', 'utf8', '-m', 'scripts.desktop_runtime', 'check') }
    'sale-preview' { @('-X', 'utf8', 'sale_test.py') }
    'sale-test' { @('-X', 'utf8', 'sale_test.py', '--submit') }
}
if ($LogPath) { & $pythonExe @scriptArgs *> $LogPath }
else { & $pythonExe @scriptArgs }
exit $LASTEXITCODE
