param([switch]$Remove)
$ErrorActionPreference = 'Stop'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principalCheck = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principalCheck.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw '请在管理员 PowerShell 中运行本脚本，以注册交互式最高权限任务。不会保存密码或启用自动模式。'
}
$taskNames = @('DeltaAssistant-Logon', 'DeltaAssistant-Watchdog')
if ($Remove) {
    foreach ($taskName in $taskNames) {
        $existingTask = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        if ($existingTask) { Unregister-ScheduledTask -TaskName $taskName -Confirm:$false }
    }
    return
}
$exePath = Join-Path $PSScriptRoot 'DeltaForceHelper.exe'
if (Test-Path -LiteralPath $exePath) {
    $execPath = $exePath
    $logonArgs = '--login --minimized --ocr-provider dml'
    $watchArgs = '--scheduled --minimized --ocr-provider dml'
} else {
    $pythonPath = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
    if (-not (Test-Path -LiteralPath $pythonPath)) { throw '请先运行 setup.ps1 创建 uv 环境，或将本脚本放在 DeltaForceHelper.exe 同目录。' }
    $panelPath = Join-Path $PSScriptRoot 'control_panel.py'
    $execPath = $pythonPath
    $logonArgs = '-X utf8 "' + $panelPath + '" --login --minimized --ocr-provider dml'
    $watchArgs = '-X utf8 "' + $panelPath + '" --scheduled --minimized --ocr-provider dml'
}
$principal = New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType Interactive -RunLevel Highest
$taskSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
$logonAction = New-ScheduledTaskAction -Execute $execPath -Argument $logonArgs -WorkingDirectory $PSScriptRoot
$watchAction = New-ScheduledTaskAction -Execute $execPath -Argument $watchArgs -WorkingDirectory $PSScriptRoot
$logonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $identity.Name
$watchTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(30) -RepetitionInterval (New-TimeSpan -Minutes 30)
Register-ScheduledTask -TaskName $taskNames[0] -Action $logonAction -Trigger $logonTrigger -Principal $principal -Settings $taskSettings -Description '登录后以工作模式启动特勤处面板。手动开启后才允许游戏操作。' -Force | Out-Null
Register-ScheduledTask -TaskName $taskNames[1] -Action $watchAction -Trigger $watchTrigger -Principal $principal -Settings $taskSettings -Description '每30分钟检查助手；显式退出后本次登录不重启。不会自动授予游戏操作许可。' -Force | Out-Null
Get-ScheduledTask -TaskName $taskNames | Select-Object TaskName, State
