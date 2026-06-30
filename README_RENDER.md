# Render デモ環境デプロイ手順

この構成は Render 無料 Web Service 向けの MES デモ環境です。本番運用ではありません。
SQLite のデータは永続化されない可能性があるため、顧客の実データは登録しないでください。

## 1. GitHubへpush

```powershell
git status
git add .
git commit -m "Prepare Render demo environment"
git push origin main
```

ブランチ名が `main` 以外の場合は、実際のブランチ名に読み替えてください。

## 2. RenderでNew Web Serviceを作成

1. Render にログインします。
2. New + から Web Service を選びます。
3. GitHub のこのリポジトリを接続します。
4. Runtime は Python を選びます。
5. Free plan を選びます。

## 3. Build Command

```text
pip install -r requirements.txt
```

## 4. Start Command

```text
uvicorn main:app --host 0.0.0.0 --port $PORT
```

プロジェクト直下の `main.py` が `app.main:app` を読み込むため、Render では上記のまま起動できます。

## 5. Environment Variables

| Key | Value | 説明 |
| --- | --- | --- |
| `ENV` | `demo` | デモ環境識別用 |
| `DEMO_MODE` | `true` | デモ環境識別用 |
| `PYTHON_VERSION` | `3.11.9` | Render のPythonバージョン指定 |
| `ADMIN_USER` | `demo` | デモ用管理者名 |
| `ADMIN_PASSWORD` | `demo1234` | デモ用管理者パスワード |

SQLite運用のため `DATABASE_URL` は不要です。

## 6. デプロイ後の確認URL

```text
https://<render-service-name>.onrender.com/
https://<render-service-name>.onrender.com/products
https://<render-service-name>.onrender.com/schedules
https://<render-service-name>.onrender.com/gantt/products
https://<render-service-name>.onrender.com/summary
```

## 7. /healthz の確認方法

```text
https://<render-service-name>.onrender.com/healthz
```

正常時:

```json
{
  "status": "ok",
  "app": "machine-mes-demo"
}
```

## 8. デモログイン情報

管理者画面:

```text
https://<render-service-name>.onrender.com/admin
```

```text
ID: demo
Password: demo1234
```

現在の管理者画面はパスワードのみを入力する簡易方式です。IDはデモ共有用の表示名として扱います。

## 9. タブレットで開く方法

1. Render の公開URLをコピーします。
2. タブレットを横向きにします。
3. Chrome、Edge、Safari などのブラウザでURLを開きます。
4. ガントチャートは横スクロールして確認します。

標準プラン説明では次の順に見せると流れが伝わりやすいです。

```text
ダッシュボード
工番一覧
工程登録
機械別ガント
製品別ガント
実績集計
稼働率レポート
```

## 10. ローカルでRender相当起動

Windows PowerShell:

```powershell
$env:PORT=8000
$env:ENV="demo"
$env:DEMO_MODE="true"
uvicorn main:app --host 0.0.0.0 --port $env:PORT
```

確認URL:

```text
http://localhost:8000/
http://localhost:8000/healthz
```

## 注意事項

- この構成は Render 無料枠向けのデモ環境です。
- Render 無料 Web Service のローカルファイルは永続化されない可能性があります。
- SQLite DB が存在しない場合、起動時にテーブルとデモ用サンプルデータを自動作成します。
- 既にDBがある場合、重複投入はしません。
- 顧客の実データは入れないでください。
- 本番運用では PostgreSQL、または有料VPS/有料Render環境を推奨します。
