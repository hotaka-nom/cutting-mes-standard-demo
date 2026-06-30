$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$PostgresUrl = "postgresql+psycopg2://mes_user:mes_password@localhost:5432/mes_db"
$HttpsUrl = "https://192.168.1.100"
$HealthUrl = "http://127.0.0.1:8000/health"

Set-Location -LiteralPath $Root

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker Desktopが見つかりません。Docker Desktopを起動してから再実行してください。"
}

if (-not (Test-Path -LiteralPath ".\.env")) {
    Copy-Item -LiteralPath ".\.env.example" -Destination ".\.env"
}

if (-not (Test-Path -LiteralPath ".\certs\mes-192.168.1.100.pem") -or
    -not (Test-Path -LiteralPath ".\certs\mes-192.168.1.100-key.pem")) {
    throw "HTTPS証明書が見つかりません。certs\README.mdを確認してください。"
}

Write-Host "=== PostgreSQLコンテナを起動します ===" -ForegroundColor Cyan
docker compose -f docker-compose.postgres.yml --env-file .env up -d

Write-Host "=== Caddy HTTPSプロキシを起動します ===" -ForegroundColor Cyan
docker compose -f docker-compose.https.yml up -d

Write-Host "=== コンテナ状態 ===" -ForegroundColor Cyan
docker compose -f docker-compose.postgres.yml --env-file .env ps
docker compose -f docker-compose.https.yml ps

$env:DATABASE_URL = $PostgresUrl

Write-Host ""
Write-Host "=== MESをPostgreSQL接続で起動します ===" -ForegroundColor Green
Write-Host "PC/iPhoneアクセスURL: $HttpsUrl" -ForegroundColor Yellow
Write-Host "内部ヘルスチェック: $HealthUrl" -ForegroundColor DarkGray
Write-Host ""

python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips="*"
