# 切削加工MES スタンダードプラン

切削加工業向けに、機械稼働、工番進捗、スケジュール、実績集計をローカルPCで管理するWebアプリです。

## 本番運用

初回起動時にサンプルユーザーを登録します。標準モデルのサンプルユーザーは、ログインIDと初期パスワードを同一値にしています。

開発用の初期データを投入する場合だけ、起動前に `MES_SEED_DEMO=1` を設定してください。通常の起動では初期データは投入されません。

## 技術構成

- Python
- FastAPI
- PostgreSQL
- Docker Compose
- Caddy HTTPS reverse proxy
- HTML / CSS / JavaScript
- ローカルPC起動
- 外部クラウド不使用

## Docker Compose運用

現在の標準運用はDocker Composeです。MES本体、PostgreSQL、Caddy HTTPSリバースプロキシをまとめて起動します。

構成:

```text
PC / iPhone
-> https://192.168.1.100
-> Caddy
-> mes-app:8000
-> PostgreSQL
```

### Docker Desktopの自動起動設定

Docker Desktopを開き、Settings > General で次を有効にしてください。

```text
Start Docker Desktop when you sign in to your computer
```

`docker-compose.yml` の各サービスは `restart: unless-stopped` を指定しているため、Docker Desktop起動後にコンテナが自動復旧します。

### 初回起動

PowerShellでMESフォルダを開き、次を実行します。

```powershell
docker compose up -d --build
```

または補助スクリプトを使います。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start_mes_docker.ps1
```

起動後のURL:

```text
https://192.168.1.100
```

### 通常起動

```powershell
docker compose up -d
```

### 停止

```powershell
docker compose down
```

通常運用では `docker compose down -v` は使わないでください。PostgreSQLデータやCaddy証明書関連volumeが削除される可能性があります。

### ログ確認

```powershell
docker compose logs -f mes-app
docker compose logs -f postgres
docker compose logs -f caddy
```

### データ保護

PostgreSQLデータはDocker volume `mes_postgres_data` に保存します。Caddyの状態は `caddy_data` / `caddy_config` に保存します。これらのvolumeは削除しないでください。

## 保存場所

```text
C:\MES\切削加工MES スタンダードプラン
```

## 起動方法

通常は次のファイルをダブルクリックしてください。

```text
MESアプリを開く.vbs
```

起動後、ブラウザで次のURLを開きます。

```text
http://127.0.0.1:8000/
```

Windows起動時に自動起動したい場合は、次のファイルをダブルクリックしてください。

```text
MES自動起動を設定する.vbs
```

## 停止方法

次のファイルをダブルクリックしてください。

```text
MESアプリを終了する.vbs
```

自動起動を解除する場合は、次のファイルをダブルクリックしてください。

```text
MES自動起動を解除する.vbs
```

## ヘルスチェック

アプリが正常に起動しているかは、次のURLで確認できます。

```text
http://127.0.0.1:8000/health
```

正常時は次のJSONを返します。

```json
{
  "status": "ok"
}
```

## 社内LANからアクセスする方法

MESアプリはLAN内の他PCやタブレットからアクセスできるように、uvicornを次の設定で起動します。

```text
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

起動後、PowerShellで次を実行して待ち受け状態を確認してください。

```powershell
netstat -ano | findstr :8000
```

次のように `0.0.0.0:8000` が表示されれば、LAN向けに待ち受けています。

```text
TCP    0.0.0.0:8000    0.0.0.0:0    LISTENING    <PID>
```

他PCやタブレットからは、MESアプリを起動しているPCのIPアドレスを使って開きます。

```text
http://<MESアプリPCのIPアドレス>:8000/
```

例:

```text
http://192.168.1.50:8000/
```

MESアプリPCのIPアドレスは、MESアプリPC上で次を実行して確認できます。

```powershell
ipconfig
```

LAN内から開けない場合は、WindowsファイアウォールでTCP 8000番の受信が許可されているか確認してください。

## ログ確認方法

起動ログは `logs` フォルダに保存されます。

```text
logs\startup.log
logs\app_startup.log
logs\uvicorn.out.log
logs\uvicorn.err.log
```

主な確認内容:

- `logs\startup.log`
  - 起動日時
  - Pythonバージョン
  - 起動コマンド
  - DB接続結果
  - FastAPI起動結果
  - uvicorn終了コード
  - 自動再起動の記録

- `logs\app_startup.log`
  - FastAPIアプリ側の起動処理
  - DB接続結果
  - 初期化処理の成功または失敗

- `logs\uvicorn.err.log`
  - uvicornまたはFastAPIのエラー

## 自動再起動

`run_server_persistent.ps1` が監視役として動作します。

uvicornが異常終了した場合、5秒後に自動で再起動します。再起動の履歴は `logs\startup.log` に記録されます。

## トラブルシュート

### ブラウザで開けない

1. `MESアプリを開く.vbs` をダブルクリックします。
2. 10秒ほど待ちます。
3. `http://127.0.0.1:8000/health` を開きます。
4. `{"status":"ok"}` が表示されるか確認します。

### 起動してもすぐ落ちる

次のログを確認してください。

```text
logs\startup.log
logs\app_startup.log
logs\uvicorn.err.log
```

DB接続エラー、Pythonエラー、ポート競合が記録されます。

### 8000番ポートが使用中

`MESアプリを終了する.vbs` をダブルクリックしてから、再度 `MESアプリを開く.vbs` を実行してください。

### DB接続エラー

`mes.db` がプロジェクトフォルダ直下に存在するか確認してください。

```text
C:\MES\切削加工MES スタンダードプラン\mes.db
```

NAS移行後は、ネットワーク切断やアクセス権限不足でDBに接続できない可能性があります。

## 主要URL

```text
http://127.0.0.1:8000/
http://127.0.0.1:8000/products
http://127.0.0.1:8000/schedules
http://127.0.0.1:8000/gantt/jobs
http://127.0.0.1:8000/admin
http://127.0.0.1:8000/health
```

## 必要ライブラリ

```powershell
pip install -r requirements.txt
```
