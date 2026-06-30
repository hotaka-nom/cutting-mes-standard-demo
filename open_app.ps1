$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Url = "http://127.0.0.1:8000/"
$ServerScript = Join-Path $Root "run_server_startup.vbs"

function Test-MesApp {
    try {
        Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2 | Out-Null
        return $true
    } catch {
        return $false
    }
}

if (-not (Test-MesApp)) {
    Start-Process -FilePath "wscript.exe" -ArgumentList "`"$ServerScript`"" -WorkingDirectory $Root -WindowStyle Hidden
}

for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Milliseconds 500
    if (Test-MesApp) {
        Start-Process $Url
        exit
    }
}

Start-Process $Url
