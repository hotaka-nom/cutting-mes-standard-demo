$ErrorActionPreference = "SilentlyContinue"

$TaskName = "MachineMESAutoStart"
Stop-ScheduledTask -TaskName $TaskName
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Output "uninstalled"
