$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Url = "http://127.0.0.1:8000/"
$LogPath = Join-Path $Root "server_autostart.log"

function Test-MesApp {
    try {
        Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2 | Out-Null
        return $true
    } catch {
        return $false
    }
}

Set-Location -LiteralPath $Root

if (Test-MesApp) {
    "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] already running" | Out-File -FilePath $LogPath -Append -Encoding UTF8
    while (Test-MesApp) {
        Start-Sleep -Seconds 30
    }
}

"[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] starting server" | Out-File -FilePath $LogPath -Append -Encoding UTF8
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --log-level warning 2>&1 |
    Out-File -FilePath $LogPath -Append -Encoding UTF8
