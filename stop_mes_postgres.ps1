$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $Root

Write-Host "=== MES uvicornを停止します ===" -ForegroundColor Cyan
Get-CimInstance Win32_Process -Filter "name = 'python.exe'" |
    Where-Object { $_.CommandLine -like "*uvicorn*" -and $_.CommandLine -like "*app.main:app*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Write-Host "=== HTTPSプロキシを停止します（volumeは削除しません） ===" -ForegroundColor Cyan
docker compose -f docker-compose.https.yml stop

Write-Host "PostgreSQLコンテナは停止していません。停止する場合は以下を実行してください。" -ForegroundColor Yellow
Write-Host "docker compose -f docker-compose.postgres.yml --env-file .env stop"
