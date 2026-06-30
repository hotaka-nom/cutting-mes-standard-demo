$ErrorActionPreference = "Continue"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Url = "http://127.0.0.1:8000/health"
$LogDir = Join-Path $Root "logs"
$LogPath = Join-Path $LogDir "startup.log"
$UvicornOut = Join-Path $LogDir "uvicorn.out.log"
$UvicornErr = Join-Path $LogDir "uvicorn.err.log"
$CommandText = "python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --log-level warning"

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Write-StartupLog {
    param([string]$Message)
    "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $Message" | Out-File -FilePath $LogPath -Append -Encoding UTF8
}

function Test-MesApp {
    try {
        $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3
        return $response.StatusCode -eq 200
    } catch {
        return $false
    }
}

function Test-MesDb {
    $dbPath = Join-Path $Root "mes.db"
    if (-not (Test-Path -LiteralPath $dbPath)) {
        Write-StartupLog "DB connection result: failed - mes.db not found"
        return $false
    }
    $dbCheck = python -c "import sqlite3; conn=sqlite3.connect('mes.db'); conn.execute('select 1').fetchone(); conn.close(); print('ok')" 2>&1
    if ($LASTEXITCODE -eq 0) {
        Write-StartupLog "DB connection result: ok"
        return $true
    }
    Write-StartupLog "DB connection result: failed - $dbCheck"
    return $false
}

Set-Location -LiteralPath $Root
Write-StartupLog "watchdog started"
Write-StartupLog "Python version: $(python --version 2>&1)"
Write-StartupLog "Startup command: $CommandText"
Test-MesDb | Out-Null

while ($true) {
    if (Test-MesApp) {
        Write-StartupLog "FastAPI startup result: already running"
        Start-Sleep -Seconds 10
        continue
    }

    Write-StartupLog "starting uvicorn"
    $process = Start-Process -FilePath "python" `
        -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--log-level", "warning") `
        -WorkingDirectory $Root `
        -WindowStyle Hidden `
        -RedirectStandardOutput $UvicornOut `
        -RedirectStandardError $UvicornErr `
        -PassThru

    $started = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Seconds 1
        if (Test-MesApp) {
            Write-StartupLog "FastAPI startup result: ok pid=$($process.Id)"
            $started = $true
            break
        }
        if ($process.HasExited) {
            break
        }
    }

    if (-not $started) {
        if ($process.HasExited) {
            Write-StartupLog "FastAPI startup result: failed process exited code=$($process.ExitCode)"
        } else {
            Write-StartupLog "FastAPI startup result: failed health check timeout pid=$($process.Id)"
        }
    }

    $process.WaitForExit()
    Write-StartupLog "uvicorn exited code=$($process.ExitCode)"
    Write-StartupLog "auto restart scheduled after abnormal exit"
    Start-Sleep -Seconds 5
}
