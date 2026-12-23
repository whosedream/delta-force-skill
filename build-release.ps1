param(
    [string]$Version = 'v1.0.0',
    [switch]$SkipTests
)
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Set-Location -LiteralPath $PSScriptRoot

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw '请先安装 uv：https://docs.astral.sh/uv/getting-started/installation/'
}

$buildVenv = Join-Path $PSScriptRoot '.venv-build'
$pythonExe = Join-Path $buildVenv 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonExe)) {
    Write-Host '[1/6] 创建隔离构建环境 .venv-build (Python 3.12)...'
    uv venv --python 3.12 $buildVenv
    if ($LASTEXITCODE -ne 0) { throw '创建构建虚拟环境失败。' }
}

Write-Host '[2/6] 同步锁定依赖并安装 PyInstaller...'
uv pip sync --python $pythonExe requirements.production.lock
if ($LASTEXITCODE -ne 0) { throw '同步依赖失败。' }
uv pip install --python $pythonExe pyinstaller
if ($LASTEXITCODE -ne 0) { throw '安装 PyInstaller 失败。' }

if (-not $SkipTests) {
    Write-Host '[3/6] 运行离线回归测试...'
    & $pythonExe -X utf8 -m unittest discover -s tests
    if ($LASTEXITCODE -ne 0) { throw '离线测试未通过，终止打包。' }
}

Write-Host '[4/6] 预拉取 RapidOCR PP-OCRv6 模型（确保绿色包离线可用）...'
& $pythonExe -X utf8 -c "from rapidocr import RapidOCR; RapidOCR()"
if ($LASTEXITCODE -ne 0) { throw 'RapidOCR 模型初始化失败。' }

Write-Host '[5/6] 执行 PyInstaller 打包 DeltaForceHelper.exe...'
$pyinstallerExe = Join-Path $buildVenv 'Scripts\pyinstaller.exe'
& $pyinstallerExe --noconfirm --clean DeltaForceHelper.spec
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller 打包失败。' }

$bundleDir = Join-Path $PSScriptRoot 'dist\DeltaForceHelper'
$docsTarget = Join-Path $bundleDir 'docs'
New-Item -ItemType Directory -Path $docsTarget -Force | Out-Null

foreach ($item in @('config.production.example.json', '.env.example', 'install-schedule.ps1', 'README.md')) {
    if (Test-Path -LiteralPath $item) {
        Copy-Item -LiteralPath $item -Destination $bundleDir -Force
    }
}
foreach ($doc in @('docs\SETUP.md', 'docs\USER_MANUAL.md')) {
    if (Test-Path -LiteralPath $doc) {
        Copy-Item -LiteralPath $doc -Destination $docsTarget -Force
    }
}

Write-Host '[6/6] 核对绿色包零本机数据泄漏并生成压缩包...'
$forbidden = @('config.json', '.env', 'logs', 'screenshots')
foreach ($name in $forbidden) {
    $bad = Join-Path $bundleDir $name
    if (Test-Path -LiteralPath $bad) {
        throw "构建包检测到禁止分发的本机文件：$bad"
    }
}
$sqliteLeaks = Get-ChildItem -LiteralPath $bundleDir -Recurse -Filter '*.sqlite3' -ErrorAction SilentlyContinue
if ($sqliteLeaks) {
    throw "构建包检测到禁止分发的数据库文件：$($sqliteLeaks[0].FullName)"
}

$zipPath = Join-Path $PSScriptRoot ("dist\DeltaForceHelper-$Version-win64.zip")
if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
Compress-Archive -Path $bundleDir -DestinationPath $zipPath -CompressionLevel Optimal
$hash = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
$shaPath = "$zipPath.sha256"
"$hash  $(Split-Path -Leaf $zipPath)" | Set-Content -LiteralPath $shaPath -Encoding Ascii

$sizeMB = [math]::Round((Get-Item -LiteralPath $zipPath).Length / 1MB, 2)
Write-Host "打包完成：$zipPath ($sizeMB MB)"
Write-Host "SHA256: $hash"
