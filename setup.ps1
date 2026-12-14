$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw '请先安装 uv，再重新运行 setup.ps1。'
}
uv venv --python 3.12 .venv
if ($LASTEXITCODE -ne 0) { throw '创建 Python 环境失败。' }
uv pip sync --python .venv\Scripts\python.exe requirements.production.lock
if ($LASTEXITCODE -ne 0) { throw '安装依赖失败。' }
if (-not (Test-Path -LiteralPath 'config.json')) {
    Copy-Item -LiteralPath 'config.production.example.json' -Destination 'config.json'
}
Write-Host '环境已准备好。运行 start-control.ps1 打开配置界面。'
