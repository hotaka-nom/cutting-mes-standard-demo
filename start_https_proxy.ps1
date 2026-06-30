$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Cert = Join-Path $Root "certs\mes-192.168.1.100.pem"
$Key = Join-Path $Root "certs\mes-192.168.1.100-key.pem"

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker Desktop is not available. Start Docker Desktop and run this script again."
}
if (-not (Test-Path -LiteralPath $Cert) -or -not (Test-Path -LiteralPath $Key)) {
    throw "HTTPS certificate files are missing. Follow certs\README.md first."
}

Set-Location -LiteralPath $Root
docker compose -f docker-compose.yml up -d
docker compose -f docker-compose.yml ps
