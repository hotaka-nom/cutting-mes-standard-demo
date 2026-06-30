# SQLite から PostgreSQL への移行手順

この手順は既存の `mes.db` を削除しません。必ずバックアップを作成してから、PostgreSQLへコピーします。

## 1. 事前バックアップ

```powershell
Copy-Item .\mes.db .\backups\mes_before_postgres_$(Get-Date -Format yyyyMMdd_HHmmss).db
```

## 2. PostgreSQLを起動

`.env.example` を参考に `.env` を作成し、パスワードを変更してください。

```powershell
docker compose -f docker-compose.postgres.yml --env-file .env up -d
```

## 3. 移行スクリプトを実行

初回移行ではPostgreSQL側のテーブルを作成し、SQLiteの全テーブルをコピーします。

```powershell
$env:DATABASE_URL="postgresql+psycopg2://mes_user:mes_password@localhost:5432/mes_db"
python .\scripts\migrate_sqlite_to_postgres.py --sqlite-db .\mes.db
```

PostgreSQL側に既にデータがある場合、既定では停止します。検証DBを作り直す場合だけ、内容を理解したうえで `--drop-target` を付けてください。

## 4. 件数確認

移行スクリプトは全テーブルについて以下をログ出力します。

- SQLite側件数
- PostgreSQL側件数
- 差異

ログは `logs/sqlite_to_postgres_migration_*.log` に保存されます。

## 5. アプリ起動

PostgreSQL本番運用では `DATABASE_URL` を設定してから起動します。

```powershell
$env:DATABASE_URL="postgresql+psycopg2://mes_user:mes_password@localhost:5432/mes_db"
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

現時点では既存アプリ本体はSQLiteの生SQLを多く使用しています。PostgreSQL移行スクリプトでデータ移行を先に検証し、アプリ本体のPostgreSQL常時接続化は段階的に進めてください。

## 6. 確認項目

- `/health` が `{"status":"ok"}` を返す
- ログインできる
- 工番一覧、工番詳細、工程追加が表示できる
- 機械別ガント、製品別ガントが表示できる
- 実績集計とCSV出力が動く
- SQLite移行前後で主要テーブル件数が一致する
