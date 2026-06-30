# PostgreSQL版 MES HTTPS起動手順

PostgreSQL版でも、iPhoneのQRカメラ利用にはHTTPSでアクセスしてください。

構成:

```text
PC / iPhone
-> https://192.168.1.100
-> Caddy Docker HTTPS reverse proxy
-> http://host.docker.internal:8000
-> FastAPI MES
-> PostgreSQL
```

## 起動

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start_mes_postgres.ps1
```

起動後、ブラウザでは以下を開きます。

```text
https://192.168.1.100
```

## 停止

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\stop_mes_postgres.ps1
```

この停止スクリプトはDocker volumeを削除しません。PostgreSQLデータを消す `docker compose down -v` は使用しないでください。

## 証明書

Caddyは以下の証明書を使用します。

```text
certs/mes-192.168.1.100.pem
certs/mes-192.168.1.100-key.pem
```

iPhoneでカメラを使うには、`certs/rootCA.pem` またはmkcertのRoot CAをiPhoneにインストールし、「完全に信頼」してください。
