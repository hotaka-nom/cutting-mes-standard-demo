$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$ShortcutName = "MES-App-AutoStart.lnk"
$StartupFolder = [Environment]::GetFolderPath("Startup")
$ShortcutPath = Join-Path $StartupFolder $ShortcutName
$TargetPath = Join-Path $Root "run_server_startup.vbs"

$Shell = New-Object -ComObject WScript.Shell
$Shortcut = $Shell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $TargetPath
$Shortcut.WorkingDirectory = $Root
$Shortcut.Description = "Start local Machine MES app server at Windows logon."
$Shortcut.Save()

Start-Process -FilePath $TargetPath
Write-Output $ShortcutPath
