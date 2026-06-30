$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $Root

Write-Host "=== MES Docker Composeを起動します ===" -ForegroundColor Cyan
docker compose up -d --build

Write-Host ""
Write-Host "=== 起動状態 ===" -ForegroundColor Cyan
docker ps --filter "name=mes-"

Write-Host ""
Write-Host "MES URL: https://192.168.1.100" -ForegroundColor Yellow
Write-Host "内部HTTP: http://127.0.0.1:8000" -ForegroundColor DarkGray
