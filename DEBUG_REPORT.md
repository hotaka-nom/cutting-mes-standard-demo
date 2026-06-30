# デバッグ結果

作成日: 2026-06-30

## 実施した確認

- Python構文確認: `python -m compileall` 成功
- SQLite整合性確認: `PRAGMA integrity_check` = `ok`
- FastAPI起動確認: Uvicornで起動成功
- ヘルスチェック: `/health` = 200、`/healthz` = 200
- ログイン確認: 管理者 `000 / 000` のPOST結果 = 303、認証後 `/` = 200
- ログイン確認: 作業者 `101 / 101` のPOST結果 = 303、認証後 `/mobile` = 200
- 主要画面確認: `/`, `/products`, `/schedules`, `/gantt/jobs`, `/records`, `/summary`, `/shipments`, `/masters/machines`, `/masters/users`, `/masters/roles`, `/mobile` はHTTP 200を確認

## データ確認

- `mes.db` の整合性: ok
- 主な行数:
  - machines: 17
  - operators: 29
  - users: 30
  - products: 15
  - processes: 108
  - machine_schedules: 8
  - operation_records: 18

## 匿名化確認

次の対象は標準モデル版から除外または置換済みです。

- `.git/`
- `backups/`
- `backups_code/`
- `logs/`
- ローカルHTTPS証明書 `.pem`
- Pythonキャッシュ
- 元の社名・人名・客先名・機械名・外注先名

## 注意点

- HTTPS証明書は導入先のIPまたはDNS名に合わせて再作成が必要です。
- `.env` の `POSTGRES_PASSWORD` と `MES_SESSION_SECRET` は本番利用前に変更してください。
