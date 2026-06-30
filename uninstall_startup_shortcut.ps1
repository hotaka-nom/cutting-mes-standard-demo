$ErrorActionPreference = "SilentlyContinue"

$ShortcutPath = Join-Path ([Environment]::GetFolderPath("Startup")) "MES-App-AutoStart.lnk"
Remove-Item -LiteralPath $ShortcutPath -Force
Write-Output "removed"
