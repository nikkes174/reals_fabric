[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $root '.venv\Scripts\python.exe'
$fabric = Join-Path $root 'fabric.py'
$taskName = 'RealsFabricLocalRenderRunner'

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Локальный Python не найден: $python. Сначала завершите setup.ps1."
}
if (-not (Test-Path -LiteralPath $fabric -PathType Leaf)) {
    throw "Не найден fabric.py: $fabric"
}
$version = (& $python -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")').Trim()
if ($LASTEXITCODE -ne 0 -or $version -ne '3.12') {
    throw "Render runner требует .venv на Python 3.12; обнаружен $version."
}
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    throw "Задача $taskName уже существует. Проверьте её владельца перед повторной установкой."
}

$userId = (whoami.exe).Trim()
$action = New-ScheduledTaskAction -Execute $python `
    -Argument ('"{0}" runner serve' -f $fabric) `
    -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
$principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -Hidden
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description 'Reels Fabric validated local video render queue; no arbitrary command execution.' | Out-Null
Start-ScheduledTask -TaskName $taskName
Write-Output "Установлен пользовательский runner: $taskName"
Write-Output "Путь проекта: $root"
Write-Output 'Дальше отправляйте проверенные задания через fabric.py runner submit.'
