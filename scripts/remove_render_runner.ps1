[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$taskName = 'RealsFabricLocalRenderRunner'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if (-not $task) {
    Write-Output "Пользовательская задача $taskName не установлена."
    exit 0
}
Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
Write-Output "Удалена пользовательская задача $taskName. Файлы очереди и логи сохранены."
