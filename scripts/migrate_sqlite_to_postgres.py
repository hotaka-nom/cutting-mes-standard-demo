from __future__ import annotations

import argparse
import logging
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

try:
    import psycopg2
    from psycopg2 import sql
except ImportError as exc:  # pragma: no cover
    raise SystemExit("psycopg2-binary is required. Run: pip install -r requirements.txt") from exc


BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_SQLITE_DB = BASE_DIR / "mes.db"
LOG_DIR = BASE_DIR / "logs"


def normalize_postgres_url(database_url: str) -> str:
    if database_url.startswith("postgresql+psycopg2://"):
        return "postgresql://" + database_url.removeprefix("postgresql+psycopg2://")
    return database_url


def quote_ident(name: str) -> sql.Identifier:
    return sql.Identifier(name)


def sqlite_type_to_postgres(column_type: str, pk: bool) -> str:
    normalized = (column_type or "").upper()
    if pk:
        return "INTEGER"
    if "INT" in normalized:
        return "INTEGER"
    if any(token in normalized for token in ("REAL", "FLOA", "DOUB")):
        return "DOUBLE PRECISION"
    if "BLOB" in normalized:
        return "BYTEA"
    return "TEXT"


def postgres_default(default_value: object) -> str | None:
    if default_value is None:
        return None
    value = str(default_value)
    if "datetime(" in value.lower():
        return "CURRENT_TIMESTAMP"
    if re.fullmatch(r"-?\d+(\.\d+)?", value):
        return value
    if value.upper() in {"NULL", "CURRENT_TIMESTAMP"}:
        return value.upper()
    if value.startswith("'") and value.endswith("'"):
        return value
    return None


def get_sqlite_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND name NOT LIKE 'sqlite_%'
        ORDER BY name
        """
    ).fetchall()
    return [row["name"] for row in rows]


def create_postgres_table(pg_conn, sqlite_conn: sqlite3.Connection, table: str) -> str | None:
    columns = sqlite_conn.execute(f"PRAGMA table_info({table})").fetchall()
    if not columns:
        return None
    definitions: list[sql.Composable] = []
    primary_key: str | None = None
    for column in columns:
        name = column["name"]
        is_pk = bool(column["pk"])
        if is_pk:
            primary_key = name
        parts = [
            quote_ident(name),
            sql.SQL(sqlite_type_to_postgres(column["type"], is_pk)),
        ]
        if column["notnull"]:
            parts.append(sql.SQL("NOT NULL"))
        default = postgres_default(column["dflt_value"])
        if default:
            parts.append(sql.SQL("DEFAULT " + default))
        definitions.append(sql.SQL(" ").join(parts))
    if primary_key:
        definitions.append(sql.SQL("PRIMARY KEY ({})").format(quote_ident(primary_key)))
    query = sql.SQL("CREATE TABLE IF NOT EXISTS {} ({})").format(
        quote_ident(table),
        sql.SQL(", ").join(definitions),
    )
    with pg_conn.cursor() as cur:
        cur.execute(query)
    return primary_key


def table_count_sqlite(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def table_count_pg(pg_conn, table: str) -> int:
    with pg_conn.cursor() as cur:
        cur.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(quote_ident(table)))
        return int(cur.fetchone()[0])


def ensure_target_empty(pg_conn, tables: list[str], drop_target: bool):
    with pg_conn.cursor() as cur:
        for table in reversed(tables):
            cur.execute("SELECT to_regclass(%s)", (f"public.{table}",))
            exists = cur.fetchone()[0]
            if not exists:
                continue
            count = table_count_pg(pg_conn, table)
            if count and not drop_target:
                raise RuntimeError(
                    f"PostgreSQL table {table} already has {count} rows. "
                    "Use --drop-target only for a verified test database."
                )
        if drop_target:
            for table in reversed(tables):
                cur.execute(sql.SQL("DROP TABLE IF EXISTS {} CASCADE").format(quote_ident(table)))


def copy_table(pg_conn, sqlite_conn: sqlite3.Connection, table: str):
    rows = sqlite_conn.execute(f"SELECT * FROM {table}").fetchall()
    if not rows:
        return
    column_names = rows[0].keys()
    insert_query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        quote_ident(table),
        sql.SQL(", ").join(quote_ident(name) for name in column_names),
        sql.SQL(", ").join(sql.Placeholder() for _ in column_names),
    )
    values = [tuple(row[name] for name in column_names) for row in rows]
    with pg_conn.cursor() as cur:
        cur.executemany(insert_query, values)


def reset_sequence(pg_conn, table: str, primary_key: str | None):
    if not primary_key:
        return
    sequence_name = f"{table}_{primary_key}_seq"
    with pg_conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE SEQUENCE IF NOT EXISTS {}").format(quote_ident(sequence_name)))
        cur.execute(
            sql.SQL("SELECT COALESCE(MAX({}), 0) FROM {}").format(
                quote_ident(primary_key),
                quote_ident(table),
            )
        )
        max_id = int(cur.fetchone()[0] or 0)
        if max_id > 0:
            cur.execute("SELECT setval(%s, %s, true)", (sequence_name, max_id))
        else:
            cur.execute("SELECT setval(%s, 1, false)", (sequence_name,))
        cur.execute(
            sql.SQL("ALTER TABLE {} ALTER COLUMN {} SET DEFAULT nextval(%s)").format(
                quote_ident(table),
                quote_ident(primary_key),
            ),
            (sequence_name,),
        )
        cur.execute(sql.SQL("ALTER SEQUENCE {} OWNED BY {}.{}").format(
            quote_ident(sequence_name),
            quote_ident(table),
            quote_ident(primary_key),
        ))


def configure_logger() -> logging.Logger:
    LOG_DIR.mkdir(exist_ok=True)
    log_path = LOG_DIR / f"sqlite_to_postgres_migration_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(log_path, encoding="utf-8"), logging.StreamHandler()],
    )
    logger = logging.getLogger("sqlite_to_postgres")
    logger.info("migration log: %s", log_path)
    return logger


def main() -> int:
    parser = argparse.ArgumentParser(description="Copy MES SQLite data into PostgreSQL.")
    parser.add_argument("--sqlite-db", default=str(DEFAULT_SQLITE_DB), help="Path to source mes.db")
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL", ""), help="PostgreSQL DATABASE_URL")
    parser.add_argument("--drop-target", action="store_true", help="Drop target tables first. Use only for test DBs.")
    args = parser.parse_args()

    logger = configure_logger()
    sqlite_path = Path(args.sqlite_db).resolve()
    if not sqlite_path.exists():
        raise SystemExit(f"SQLite DB not found: {sqlite_path}")
    if not args.database_url:
        raise SystemExit("DATABASE_URL is required for PostgreSQL migration.")
    parsed = urlparse(args.database_url)
    if not parsed.scheme.startswith("postgresql"):
        raise SystemExit("DATABASE_URL must start with postgresql:// or postgresql+psycopg2://")

    logger.info("SQLite source: %s", sqlite_path)
    logger.info("PostgreSQL target: %s://%s/%s", parsed.scheme, parsed.netloc, parsed.path.lstrip("/"))

    sqlite_conn = sqlite3.connect(sqlite_path)
    sqlite_conn.row_factory = sqlite3.Row
    pg_conn = psycopg2.connect(normalize_postgres_url(args.database_url))
    pg_conn.autocommit = False
    try:
        tables = get_sqlite_tables(sqlite_conn)
        logger.info("tables: %s", ", ".join(tables))
        ensure_target_empty(pg_conn, tables, args.drop_target)
        primary_keys: dict[str, str | None] = {}
        for table in tables:
            primary_keys[table] = create_postgres_table(pg_conn, sqlite_conn, table)
        for table in tables:
            copy_table(pg_conn, sqlite_conn, table)
            reset_sequence(pg_conn, table, primary_keys[table])
        pg_conn.commit()

        logger.info("count comparison:")
        has_diff = False
        for table in tables:
            sqlite_count = table_count_sqlite(sqlite_conn, table)
            pg_count = table_count_pg(pg_conn, table)
            diff = pg_count - sqlite_count
            has_diff = has_diff or diff != 0
            logger.info("%s sqlite=%s postgres=%s diff=%+d", table, sqlite_count, pg_count, diff)
        return 1 if has_diff else 0
    except Exception:
        pg_conn.rollback()
        logger.exception("migration failed")
        raise
    finally:
        sqlite_conn.close()
        pg_conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
