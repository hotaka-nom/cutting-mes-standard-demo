import hashlib
import os
import re
import secrets
import sqlite3
from datetime import date, datetime, time, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "mes.db"
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DB_PATH}")
STANDARD_PROCESS_NAMES = ["荒加工", "研磨", "仕上げ加工", "検査", "出荷"]
TEMPLATE_PROCESS_NAMES = ["側面加工", "荒加工", "外注加工", "研磨加工", "仕上げ加工", "ワイヤー加工", "検査", "梱包", "出荷"]


def is_postgres():
    return DATABASE_URL.startswith(("postgresql://", "postgresql+psycopg2://"))


def postgres_dsn():
    if DATABASE_URL.startswith("postgresql+psycopg2://"):
        return "postgresql://" + DATABASE_URL.removeprefix("postgresql+psycopg2://")
    return DATABASE_URL


def translate_postgres_sql(sql: str) -> str:
    translated = sql.strip()
    translated = re.sub(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", translated, flags=re.IGNORECASE)
    translated = re.sub(r"\bBEGIN\s+IMMEDIATE\b", "BEGIN", translated, flags=re.IGNORECASE)
    translated = translated.replace("datetime('now', 'localtime')", "CURRENT_TIMESTAMP")
    translated = translated.replace("datetime('now','localtime')", "CURRENT_TIMESTAMP")
    translated = translated.replace("SELECT last_insert_rowid()", "SELECT LASTVAL()")
    translated = re.sub(r"GROUP_CONCAT\(([^)]+)\)", r"STRING_AGG(CAST(\1 AS text), ',')", translated, flags=re.IGNORECASE)
    translated = re.sub(r"datetime\(([^)]+)\)", r"CAST(\1 AS timestamp)", translated, flags=re.IGNORECASE)
    translated = re.sub(r"date\(([^)]+)\)", r"CAST(\1 AS date)", translated, flags=re.IGNORECASE)
    translated = translated.replace("?", "%s")
    if re.match(r"INSERT INTO\s+process_masters\b", translated, re.IGNORECASE) and "ON CONFLICT" not in translated.upper():
        translated += " ON CONFLICT (name) DO NOTHING"
    elif re.match(r"INSERT INTO\s+pause_reasons\b", translated, re.IGNORECASE) and "ON CONFLICT" not in translated.upper():
        translated += " ON CONFLICT (name) DO NOTHING"
    elif re.match(r"INSERT INTO\s+stop_reasons\b", translated, re.IGNORECASE) and "ON CONFLICT" not in translated.upper():
        translated += " ON CONFLICT (name) DO NOTHING"
    elif re.match(r"INSERT INTO\s+process_templates\b", translated, re.IGNORECASE) and "ON CONFLICT" not in translated.upper():
        translated += " ON CONFLICT (name) DO NOTHING"
    return translated


class PostgresCursorAdapter:
    def __init__(self, cursor):
        self.cursor = cursor

    def fetchone(self):
        return self.cursor.fetchone()

    def fetchall(self):
        return self.cursor.fetchall()

    def __iter__(self):
        return iter(self.cursor)


class PostgresConnectionAdapter:
    def __init__(self):
        import psycopg2
        import psycopg2.extras

        self._conn = psycopg2.connect(postgres_dsn(), cursor_factory=psycopg2.extras.DictCursor)

    def execute(self, sql, params=()):
        cursor = self._conn.cursor()
        translated = translate_postgres_sql(sql)
        if params:
            cursor.execute(translated, params)
        else:
            cursor.execute(translated)
        return PostgresCursorAdapter(cursor)

    def executemany(self, sql, seq_of_params):
        cursor = self._conn.cursor()
        cursor.executemany(translate_postgres_sql(sql), seq_of_params)
        return PostgresCursorAdapter(cursor)

    def executescript(self, script):
        for statement in script.split(";"):
            if statement.strip():
                self.execute(statement)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def get_db():
    if is_postgres():
        return PostgresConnectionAdapter()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_postgres_standard_processes():
    """Normalize migrated process master names in PostgreSQL without creating demo data."""
    conn = get_db()
    try:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_process_masters_name_unique ON process_masters(name)")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_pause_reasons_name_unique ON pause_reasons(name)")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_stop_reasons_name_unique ON stop_reasons(name)")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_process_templates_name_unique ON process_templates(name)")
        conn.execute("UPDATE process_masters SET name = '外注加工' WHERE name = '外注' AND NOT EXISTS(SELECT 1 FROM process_masters WHERE name = '外注加工')")
        conn.execute("UPDATE process_masters SET name = '研磨加工' WHERE name = '研磨' AND NOT EXISTS(SELECT 1 FROM process_masters WHERE name = '研磨加工')")
        conn.execute("UPDATE process_masters SET name = 'ワイヤー加工' WHERE name = 'ワイヤー' AND NOT EXISTS(SELECT 1 FROM process_masters WHERE name = 'ワイヤー加工')")
        conn.execute("UPDATE process_masters SET display_order = 30, is_active = 0 WHERE name = '外注' AND EXISTS(SELECT 1 FROM process_masters WHERE name = '外注加工')")
        conn.execute("UPDATE process_masters SET display_order = 40, is_active = 0 WHERE name = '研磨' AND EXISTS(SELECT 1 FROM process_masters WHERE name = '研磨加工')")
        conn.execute("UPDATE process_masters SET display_order = 60, is_active = 0 WHERE name = 'ワイヤー' AND EXISTS(SELECT 1 FROM process_masters WHERE name = 'ワイヤー加工')")
        standards = [
            ("側面加工", 10),
            ("荒加工", 20),
            ("外注加工", 30),
            ("研磨加工", 40),
            ("仕上げ加工", 50),
            ("ワイヤー加工", 60),
            ("検査", 70),
            ("梱包", 80),
            ("出荷", 90),
        ]
        for name, display_order in standards:
            conn.execute(
                """
                INSERT INTO process_masters(name, display_order, is_active)
                VALUES (?, ?, 1)
                ON CONFLICT (name) DO NOTHING
                """,
                (name, display_order),
            )
            conn.execute(
                "UPDATE process_masters SET display_order = ?, is_active = 1 WHERE name = ?",
                (display_order, name),
            )
        conn.execute("UPDATE processes SET name = '外注加工' WHERE name = '外注'")
        conn.execute("UPDATE processes SET name = '研磨加工' WHERE name = '研磨'")
        conn.execute("UPDATE processes SET name = 'ワイヤー加工' WHERE name = 'ワイヤー'")
        conn.execute(
            """
            UPDATE processes
            SET process_master_id = process_masters.id,
                process_no = process_masters.display_order
            FROM process_masters
            WHERE processes.name = process_masters.name
              AND process_masters.is_active = 1
            """
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_process_machine_links():
    """Create and backfill process-machine links without touching production data."""
    conn = get_db()
    try:
        if is_postgres():
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS process_machine_links (
                    id SERIAL PRIMARY KEY,
                    process_id INTEGER NOT NULL,
                    machine_id INTEGER NOT NULL,
                    priority INTEGER NOT NULL DEFAULT 0,
                    is_default INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    note TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(process_id, machine_id)
                )
                """
            )
        else:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS process_machine_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    process_id INTEGER NOT NULL,
                    machine_id INTEGER NOT NULL,
                    priority INTEGER NOT NULL DEFAULT 0,
                    is_default INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    note TEXT,
                    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                    UNIQUE(process_id, machine_id),
                    FOREIGN KEY(process_id) REFERENCES process_masters(id),
                    FOREIGN KEY(machine_id) REFERENCES machines(id)
                )
                """
            )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_process_machine_links_process ON process_machine_links(process_id, is_active, priority)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_process_machine_links_machine ON process_machine_links(machine_id, is_active)")

        existing = conn.execute("SELECT COUNT(*) AS count FROM process_machine_links").fetchone()["count"]
        if not existing:
            defaults = [
                ("側面加工", "Y", "サンプル標準初期設定: 側面加工"),
                ("荒加工", "A", "サンプル標準初期設定: 荒加工"),
                ("研磨加工", "G", "サンプル標準初期設定: 研磨加工"),
                ("研磨", "G", "サンプル標準初期設定: 研磨"),
                ("仕上げ加工", "S", "サンプル標準初期設定: 仕上げ加工"),
                ("仕上げ", "S", "サンプル標準初期設定: 仕上げ"),
                ("ワイヤー加工", "W", "サンプル標準初期設定: ワイヤー加工"),
                ("ワイヤー", "W", "サンプル標準初期設定: ワイヤー"),
            ]
            for process_name, machine_prefix, note in defaults:
                process_rows = conn.execute(
                    "SELECT id FROM process_masters WHERE name = ? AND is_active = 1",
                    (process_name,),
                ).fetchall()
                machine_rows = conn.execute(
                    "SELECT id FROM machines WHERE is_active = 1 AND UPPER(code) LIKE ? ORDER BY display_order, code",
                    (f"{machine_prefix}%",),
                ).fetchall()
                for process in process_rows:
                    for index, machine in enumerate(machine_rows, start=1):
                        exists = conn.execute(
                            "SELECT id FROM process_machine_links WHERE process_id = ? AND machine_id = ?",
                            (process["id"], machine["id"]),
                        ).fetchone()
                        if exists:
                            continue
                        conn.execute(
                            """
                            INSERT INTO process_machine_links(process_id, machine_id, priority, is_default, is_active, note)
                            VALUES (?, ?, ?, ?, 1, ?)
                            """,
                            (process["id"], machine["id"], index, 1 if index == 1 else 0, note),
                        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_operator_candidate_schema():
    """Create operator-candidate flags and process-user links without deleting data."""
    conn = get_db()
    try:
        if is_postgres():
            existed = conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM information_schema.columns
                WHERE table_name = 'users'
                  AND column_name = 'is_operator'
                """
            ).fetchone()["count"] > 0
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_operator INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS process_operator_links (
                    id SERIAL PRIMARY KEY,
                    process_master_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    note TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(process_master_id, user_id)
                )
                """
            )
        else:
            existed = bool([row for row in conn.execute("PRAGMA table_info(users)").fetchall() if row["name"] == "is_operator"])
            ensure_column(conn, "users", "is_operator", "INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS process_operator_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    process_master_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    note TEXT,
                    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                    UNIQUE(process_master_id, user_id),
                    FOREIGN KEY(process_master_id) REFERENCES process_masters(id),
                    FOREIGN KEY(user_id) REFERENCES users(id)
                )
                """
            )

        conn.execute("CREATE INDEX IF NOT EXISTS idx_process_operator_links_process ON process_operator_links(process_master_id, is_active)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_process_operator_links_user ON process_operator_links(user_id, is_active)")
        if not existed:
            conn.execute(
                """
                UPDATE users
                SET is_operator = 1
                WHERE is_active = 1
                  AND operator_id IS NOT NULL
                  AND role = 'worker'
                """
            )
        conn.execute("UPDATE users SET is_operator = 0 WHERE is_active = 0")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_material_arrival_date():
    """Add product material-arrival date without rebuilding existing data."""
    conn = get_db()
    try:
        if is_postgres():
            conn.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS material_arrival_date TEXT")
        else:
            ensure_column(conn, "products", "material_arrival_date", "TEXT")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_process_cancel_columns():
    """Add process cancellation metadata without deleting existing rows."""
    conn = get_db()
    try:
        if is_postgres():
            conn.execute("ALTER TABLE processes ADD COLUMN IF NOT EXISTS is_cancelled INTEGER NOT NULL DEFAULT 0")
            conn.execute("ALTER TABLE processes ADD COLUMN IF NOT EXISTS cancelled_at TEXT")
            conn.execute("ALTER TABLE processes ADD COLUMN IF NOT EXISTS cancelled_by INTEGER")
            conn.execute("ALTER TABLE processes ADD COLUMN IF NOT EXISTS cancel_reason TEXT")
        else:
            ensure_column(conn, "processes", "is_cancelled", "INTEGER NOT NULL DEFAULT 0")
            ensure_column(conn, "processes", "cancelled_at", "TEXT")
            ensure_column(conn, "processes", "cancelled_by", "INTEGER")
            ensure_column(conn, "processes", "cancel_reason", "TEXT")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_product_cancel_columns():
    """Add product cancellation metadata without deleting existing rows."""
    conn = get_db()
    try:
        if is_postgres():
            conn.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS is_cancelled INTEGER NOT NULL DEFAULT 0")
            conn.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS cancelled_at TEXT")
            conn.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS cancelled_by INTEGER")
            conn.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS cancel_reason TEXT")
        else:
            ensure_column(conn, "products", "is_cancelled", "INTEGER NOT NULL DEFAULT 0")
            ensure_column(conn, "products", "cancelled_at", "TEXT")
            ensure_column(conn, "products", "cancelled_by", "INTEGER")
            ensure_column(conn, "products", "cancel_reason", "TEXT")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_role_master_schema():
    """Create role master tables and user retirement columns without data loss."""
    default_roles = [
        ("system_admin", "システム管理者", "システム全体を管理する最上位ロール", 1),
        ("admin", "管理者", "既存互換用の管理者ロール", 1),
        ("president", "社長", "経営者向け管理ロール", 1),
        ("factory_manager", "工場管理者", "工場運用管理ロール", 1),
        ("manager", "管理者", "現場管理ロール", 1),
        ("office", "OFFICE", "事務・総務ロール", 1),
        ("worker", "作業者", "現場作業者ロール", 1),
    ]
    conn = get_db()
    try:
        if is_postgres():
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS deleted_at TEXT")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS deleted_by INTEGER")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS delete_reason TEXT")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS roles (
                    id SERIAL PRIMARY KEY,
                    role_key TEXT NOT NULL UNIQUE,
                    role_name TEXT NOT NULL,
                    description TEXT,
                    is_system_role INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS role_permissions (
                    id SERIAL PRIMARY KEY,
                    role_id INTEGER NOT NULL,
                    permission_key TEXT NOT NULL,
                    allowed INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(role_id, permission_key)
                )
                """
            )
        else:
            ensure_column(conn, "users", "deleted_at", "TEXT")
            ensure_column(conn, "users", "deleted_by", "INTEGER")
            ensure_column(conn, "users", "delete_reason", "TEXT")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS roles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role_key TEXT NOT NULL UNIQUE,
                    role_name TEXT NOT NULL,
                    description TEXT,
                    is_system_role INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS role_permissions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role_id INTEGER NOT NULL,
                    permission_key TEXT NOT NULL,
                    allowed INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                    UNIQUE(role_id, permission_key),
                    FOREIGN KEY(role_id) REFERENCES roles(id)
                )
                """
            )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_roles_key_active ON roles(role_key, is_active)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_role_permissions_role ON role_permissions(role_id)")
        for role_key, role_name, description, is_system_role in default_roles:
            existing = conn.execute("SELECT id FROM roles WHERE role_key = ?", (role_key,)).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE roles
                    SET role_name = ?, description = ?, is_system_role = ?, is_active = 1, updated_at = CURRENT_TIMESTAMP
                    WHERE role_key = ?
                    """,
                    (role_name, description, is_system_role, role_key),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO roles(role_key, role_name, description, is_system_role, is_active)
                    VALUES (?, ?, ?, ?, 1)
                    """,
                    (role_key, role_name, description, is_system_role),
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_reason_master_schema():
    """Create generic reason master rows for delete/cancel/hold reasons."""
    defaults = [
        ("delete", "テストデータ削除", ""),
        ("delete", "誤登録", ""),
        ("delete", "重複登録", ""),
        ("delete", "その他", ""),
        ("cancel", "誤登録", ""),
        ("cancel", "受注取消", ""),
        ("cancel", "客先都合", ""),
        ("cancel", "工程変更", ""),
        ("cancel", "テストデータ", ""),
        ("cancel", "その他", ""),
        ("hold", "材料待ち", ""),
        ("hold", "図面確認", ""),
        ("hold", "客先確認", ""),
        ("hold", "工程調整", ""),
        ("hold", "その他", ""),
    ]
    conn = get_db()
    try:
        if is_postgres():
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS reason_masters (
                    id SERIAL PRIMARY KEY,
                    reason_type TEXT NOT NULL,
                    name TEXT NOT NULL,
                    note TEXT,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(reason_type, name)
                )
                """
            )
        else:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS reason_masters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    reason_type TEXT NOT NULL,
                    name TEXT NOT NULL,
                    note TEXT,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                    UNIQUE(reason_type, name)
                )
                """
            )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_reason_masters_type_active ON reason_masters(reason_type, is_active)")
        for reason_type, name, note in defaults:
            if conn.execute("SELECT id FROM reason_masters WHERE reason_type = ? AND name = ?", (reason_type, name)).fetchone():
                continue
            conn.execute(
                "INSERT INTO reason_masters(reason_type, name, note, is_active) VALUES (?, ?, ?, 1)",
                (reason_type, name, note),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_column(conn, table_name, column_name, column_definition):
    columns = {
        row["name"] for row in conn.execute(f"PRAGMA table_info({table_name})")
    }
    if column_name not in columns:
        conn.execute(
            f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}"
        )


def ensure_products_unique_scope(conn):
    """Allow the same job number for different product names.

    Older databases were created with products.product_no UNIQUE. The shop
    workflow treats customer + job number + product name as the unique unit,
    so preserve product IDs while rebuilding the table without that single
    column unique constraint.
    """
    index_rows = conn.execute("PRAGMA index_list(products)").fetchall()
    product_no_unique = False
    for index in index_rows:
        if not index["unique"]:
            continue
        columns = [row["name"] for row in conn.execute(f"PRAGMA index_info({index['name']})")]
        if columns == ["product_no"]:
            product_no_unique = True
            break
    if product_no_unique:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(
            """
            CREATE TABLE products_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_no TEXT NOT NULL,
                name TEXT NOT NULL,
                customer TEXT,
                target_hours REAL NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1,
                quantity INTEGER NOT NULL DEFAULT 1,
                due_date TEXT,
                status TEXT NOT NULL DEFAULT '進行中',
                note TEXT,
                created_at TEXT,
                is_sample INTEGER NOT NULL DEFAULT 0,
                product_name TEXT,
                job_no TEXT,
                product_code TEXT,
                material_plan_date TEXT,
                material_actual_date TEXT,
                qr_code_value TEXT,
                updated_at TEXT,
                CHECK(status IN ('進行中', '完了', '保留', 'キャンセル'))
            )
            """
        )
        conn.execute(
            """
            INSERT INTO products_new(
                id, product_no, name, customer, target_hours, is_active,
                quantity, due_date, status, note, created_at, is_sample,
                product_name, job_no, product_code, material_plan_date,
                material_actual_date, qr_code_value, updated_at
            )
            SELECT id, product_no, name, customer, target_hours, is_active,
                   quantity, due_date, status, note, created_at, is_sample,
                   product_name, job_no, product_code, material_plan_date,
                   material_actual_date, qr_code_value, updated_at
            FROM products
            """
        )
        conn.execute("DROP TABLE products")
        conn.execute("ALTER TABLE products_new RENAME TO products")
        conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_products_customer_job_name_unique
        ON products(COALESCE(customer, ''), product_no, name)
        WHERE is_active = 1
        """
    )


def hash_password(password: str):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), 210_000)
    return f"pbkdf2_sha256$210000${salt}${digest.hex()}"


def verify_password(password: str, stored_hash: str | None):
    if not stored_hash or not stored_hash.startswith("pbkdf2_sha256$"):
        return False
    try:
        algorithm, rounds, salt, expected = stored_hash.split("$", 3)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), int(rounds)).hex()
        return secrets.compare_digest(actual, expected)
    except (TypeError, ValueError):
        return False


PRODUCTION_USERS = [
    ("000", "システム管理者", "system_admin"),
    ("001", "代表者01", "president"),
    ("010", "管理者01", "manager"),
    ("011", "管理者02", "manager"),
    ("012", "管理者03", "manager"),
    ("013", "管理者04", "manager"),
    ("020", "事務担当01", "office"),
    ("021", "事務担当02", "office"),
    ("101", "作業者01", "worker"),
    ("102", "作業者02", "worker"),
    ("103", "作業者03", "worker"),
    ("104", "作業者04", "worker"),
    ("105", "作業者05", "worker"),
    ("106", "作業者06", "worker"),
    ("107", "作業者07", "worker"),
    ("108", "作業者08", "worker"),
    ("109", "作業者09", "worker"),
    ("110", "作業者10", "worker"),
    ("111", "作業者11", "worker"),
    ("112", "作業者12", "worker"),
    ("113", "作業者13", "worker"),
    ("114", "作業者14", "worker"),
    ("115", "作業者15", "worker"),
    ("116", "作業者16", "worker"),
    ("117", "作業者17", "worker"),
]


def _seed_templates(conn):
    """Create the two editable, initial templates without touching existing processes."""
    definitions = [
        (
            "標準・外注あり",
            True,
            [
                (10, "側面加工", "internal", 1),
                (20, "荒加工", "internal", 1),
                (30, "外注", "outsource", 0),
                (40, "研磨加工", "internal", 1),
                (50, "仕上げ加工", "internal", 1),
                (60, "ワイヤー加工", "internal", 1),
                (70, "検査", "inspection", 0),
                (80, "梱包", "packing", 0),
                (90, "出荷", "shipping", 0),
            ],
        ),
        (
            "標準・外注なし",
            False,
            [
                (10, "側面加工", "internal", 1),
                (20, "荒加工", "internal", 1),
                (30, "研磨加工", "internal", 1),
                (40, "仕上げ加工", "internal", 1),
                (50, "ワイヤー加工", "internal", 1),
                (60, "検査", "inspection", 0),
                (70, "梱包", "packing", 0),
                (80, "出荷", "shipping", 0),
            ],
        ),
    ]
    for name, has_outsource, steps in definitions:
        conn.execute(
            "INSERT OR IGNORE INTO process_templates(name, has_outsource, is_active) VALUES (?, ?, 1)",
            (name, int(has_outsource)),
        )
        template_id = conn.execute(
            "SELECT id FROM process_templates WHERE name = ?", (name,)
        ).fetchone()["id"]
        for step_order, process_name, process_type, setup_required in steps:
            conn.execute(
                """
                INSERT OR IGNORE INTO process_template_steps(
                    template_id, step_order, process_name, process_type, setup_required
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (template_id, step_order, process_name, process_type, setup_required),
            )


def init_db():
    conn = get_db()
    conn.executescript(
        """
        PRAGMA foreign_keys = ON;

        CREATE TABLE IF NOT EXISTS machines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            manufacturer TEXT,
            model TEXT,
            category TEXT,
            hourly_rate REAL NOT NULL DEFAULT 0,
            display_order INTEGER NOT NULL DEFAULT 0,
            note TEXT,
            is_active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS operators (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_no TEXT NOT NULL,
            name TEXT NOT NULL,
            customer TEXT,
            quantity INTEGER NOT NULL DEFAULT 1,
            due_date TEXT,
            note TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            status TEXT NOT NULL DEFAULT '進行中',
            target_hours REAL NOT NULL DEFAULT 0,
            is_sample INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            CHECK(status IN ('進行中', '完了', '保留', 'キャンセル'))
        );

        CREATE TABLE IF NOT EXISTS process_masters (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            category TEXT,
            standard_minutes INTEGER NOT NULL DEFAULT 0,
            display_order INTEGER NOT NULL DEFAULT 0,
            note TEXT,
            is_active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS processes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            process_master_id INTEGER,
            process_no INTEGER NOT NULL,
            name TEXT NOT NULL,
            target_hours REAL NOT NULL DEFAULT 0,
            planned_minutes INTEGER NOT NULL DEFAULT 0,
            default_machine_id INTEGER,
            progress_status TEXT NOT NULL DEFAULT 'not_started',
            started_at TEXT,
            completed_at TEXT,
            FOREIGN KEY(product_id) REFERENCES products(id),
            FOREIGN KEY(process_master_id) REFERENCES process_masters(id),
            FOREIGN KEY(default_machine_id) REFERENCES machines(id)
        );

        CREATE TABLE IF NOT EXISTS operation_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            machine_id INTEGER NOT NULL,
            product_id INTEGER,
            process_id INTEGER,
            operator_id INTEGER,
            event_type TEXT NOT NULL,
            work_phase TEXT NOT NULL DEFAULT 'machining',
            note TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(machine_id) REFERENCES machines(id),
            FOREIGN KEY(product_id) REFERENCES products(id),
            FOREIGN KEY(process_id) REFERENCES processes(id),
            FOREIGN KEY(operator_id) REFERENCES operators(id)
        );

        CREATE TABLE IF NOT EXISTS operation_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            machine_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            process_id INTEGER NOT NULL,
            operator_id INTEGER NOT NULL,
            start_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            end_at TEXT,
            duration_minutes INTEGER,
            planned_minutes INTEGER NOT NULL DEFAULT 0,
            variance_minutes INTEGER,
            achievement_rate REAL,
            work_phase TEXT NOT NULL DEFAULT 'machining',
            status TEXT NOT NULL DEFAULT 'running',
            start_note TEXT,
            stop_note TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(machine_id) REFERENCES machines(id),
            FOREIGN KEY(product_id) REFERENCES products(id),
            FOREIGN KEY(process_id) REFERENCES processes(id),
            FOREIGN KEY(operator_id) REFERENCES operators(id),
            CHECK(status IN ('running', 'stopped')),
            CHECK((end_at IS NULL AND duration_minutes IS NULL AND status = 'running')
               OR (end_at IS NOT NULL AND duration_minutes IS NOT NULL AND status = 'stopped'))
        );

        CREATE TABLE IF NOT EXISTS machine_schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            process_id INTEGER NOT NULL,
            machine_id INTEGER NOT NULL,
            operator_id INTEGER,
            planned_start_at TEXT NOT NULL,
            planned_end_at TEXT NOT NULL,
            note TEXT,
            status TEXT NOT NULL DEFAULT 'not_started',
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(product_id) REFERENCES products(id),
            FOREIGN KEY(process_id) REFERENCES processes(id),
            FOREIGN KEY(machine_id) REFERENCES machines(id),
            FOREIGN KEY(operator_id) REFERENCES operators(id),
            CHECK(status IN ('not_started', 'in_progress', 'completed', 'delayed', 'on_hold'))
        );

        CREATE TABLE IF NOT EXISTS schedule_change_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            schedule_id INTEGER NOT NULL,
            changed_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            changed_by TEXT NOT NULL,
            before_json TEXT NOT NULL,
            after_json TEXT NOT NULL,
            FOREIGN KEY(schedule_id) REFERENCES machine_schedules(id)
        );

        CREATE TABLE IF NOT EXISTS product_delete_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            deleted_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            deleted_by TEXT NOT NULL,
            product_no TEXT NOT NULL,
            customer TEXT,
            product_name TEXT,
            delete_reason TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS process_templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            has_outsource INTEGER NOT NULL DEFAULT 0,
            note TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        );

        CREATE TABLE IF NOT EXISTS process_template_steps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            template_id INTEGER NOT NULL,
            step_order INTEGER NOT NULL,
            process_name TEXT NOT NULL,
            process_type TEXT NOT NULL DEFAULT 'internal',
            setup_required INTEGER NOT NULL DEFAULT 0,
            default_machine_id INTEGER,
            default_days INTEGER NOT NULL DEFAULT 0,
            outsource_process_id INTEGER,
            note TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(template_id) REFERENCES process_templates(id),
            FOREIGN KEY(default_machine_id) REFERENCES machines(id),
            UNIQUE(template_id, step_order)
        );

        CREATE TABLE IF NOT EXISTS pause_reasons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            note TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        );

        CREATE TABLE IF NOT EXISTS stop_reasons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            note TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        );

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'worker',
            operator_id INTEGER,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(operator_id) REFERENCES operators(id)
        );

        CREATE TABLE IF NOT EXISTS operation_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            process_id INTEGER NOT NULL,
            operator_id INTEGER,
            machine_id INTEGER,
            event_type TEXT NOT NULL,
            work_phase TEXT NOT NULL DEFAULT 'machining',
            event_time TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            pause_reason_id INTEGER,
            pause_reason_text TEXT,
            stop_reason_id INTEGER,
            stop_reason_text TEXT,
            good_qty INTEGER,
            defect_qty INTEGER,
            note TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(product_id) REFERENCES products(id),
            FOREIGN KEY(process_id) REFERENCES processes(id),
            FOREIGN KEY(operator_id) REFERENCES operators(id),
            FOREIGN KEY(machine_id) REFERENCES machines(id),
            FOREIGN KEY(pause_reason_id) REFERENCES pause_reasons(id)
        );

        CREATE TABLE IF NOT EXISTS outsource_vendors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            main_process TEXT,
            note TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        );

        CREATE TABLE IF NOT EXISTS outsource_processes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            default_vendor_id INTEGER,
            next_process_name TEXT,
            note TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(default_vendor_id) REFERENCES outsource_vendors(id)
        );

        CREATE TABLE IF NOT EXISTS outsource_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            process_id INTEGER NOT NULL,
            outsource_process_id INTEGER,
            vendor_id INTEGER,
            shipped_date TEXT,
            due_date TEXT,
            returned_date TEXT,
            status TEXT NOT NULL DEFAULT 'shipped',
            handled_by_user_id INTEGER,
            note TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(product_id) REFERENCES products(id),
            FOREIGN KEY(process_id) REFERENCES processes(id),
            FOREIGN KEY(outsource_process_id) REFERENCES outsource_processes(id),
            FOREIGN KEY(vendor_id) REFERENCES outsource_vendors(id),
            FOREIGN KEY(handled_by_user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS shipments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            shipped_date TEXT NOT NULL,
            shipped_by_user_id INTEGER,
            note TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(product_id) REFERENCES products(id),
            FOREIGN KEY(shipped_by_user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            action_type TEXT NOT NULL,
            target_table TEXT NOT NULL,
            target_id INTEGER,
            before_value TEXT,
            after_value TEXT,
            reason TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(user_id) REFERENCES users(id)
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_operation_records_one_running_machine
            ON operation_records(machine_id)
            WHERE status = 'running';

        CREATE UNIQUE INDEX IF NOT EXISTS idx_processes_product_process_no
            ON processes(product_id, process_no);

        CREATE INDEX IF NOT EXISTS idx_machine_schedules_machine_time
            ON machine_schedules(machine_id, planned_start_at, planned_end_at);

        CREATE INDEX IF NOT EXISTS idx_schedule_change_logs_schedule
            ON schedule_change_logs(schedule_id, changed_at);
        """
    )
    ensure_column(conn, "machines", "manufacturer", "TEXT")
    ensure_column(conn, "machines", "model", "TEXT")
    ensure_column(conn, "machines", "category", "TEXT")
    ensure_column(conn, "machines", "display_order", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(conn, "machines", "note", "TEXT")
    ensure_column(conn, "machines", "machine_code", "TEXT")
    ensure_column(conn, "machines", "qr_code_value", "TEXT")
    ensure_column(conn, "machines", "department", "TEXT")
    ensure_column(conn, "machines", "created_at", "TEXT")
    ensure_column(conn, "machines", "updated_at", "TEXT")
    ensure_column(conn, "operators", "login_user_id", "INTEGER")
    ensure_column(conn, "operators", "department", "TEXT")
    ensure_column(conn, "operators", "created_at", "TEXT")
    ensure_column(conn, "operators", "updated_at", "TEXT")
    ensure_column(conn, "users", "employee_no", "TEXT")
    ensure_column(conn, "users", "display_name", "TEXT")
    ensure_column(conn, "users", "worker_id", "INTEGER")
    ensure_column(conn, "users", "login_id", "TEXT")
    ensure_column(conn, "processes", "process_master_id", "INTEGER")
    ensure_column(conn, "processes", "planned_minutes", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(conn, "processes", "progress_status", "TEXT NOT NULL DEFAULT 'not_started'")
    ensure_column(conn, "processes", "started_at", "TEXT")
    ensure_column(conn, "processes", "completed_at", "TEXT")
    ensure_column(conn, "processes", "process_type", "TEXT NOT NULL DEFAULT 'internal'")
    ensure_column(conn, "processes", "setup_required", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(conn, "processes", "planned_start_date", "TEXT")
    ensure_column(conn, "processes", "planned_end_date", "TEXT")
    ensure_column(conn, "processes", "planned_machine_id", "INTEGER")
    ensure_column(conn, "processes", "actual_start_time", "TEXT")
    ensure_column(conn, "processes", "actual_end_time", "TEXT")
    ensure_column(conn, "processes", "current_status", "TEXT NOT NULL DEFAULT 'not_started'")
    ensure_column(conn, "processes", "outsource_process_id", "INTEGER")
    ensure_column(conn, "processes", "paused_from_status", "TEXT")
    ensure_column(conn, "processes", "stopped_from_status", "TEXT")
    ensure_column(conn, "processes", "stop_reason_id", "INTEGER")
    ensure_column(conn, "processes", "stop_reason_text", "TEXT")
    ensure_column(conn, "processes", "is_cancelled", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(conn, "processes", "cancelled_at", "TEXT")
    ensure_column(conn, "processes", "cancelled_by", "INTEGER")
    ensure_column(conn, "processes", "cancel_reason", "TEXT")
    ensure_column(conn, "operation_logs", "stop_reason_id", "INTEGER")
    ensure_column(conn, "operation_logs", "stop_reason_text", "TEXT")
    ensure_column(conn, "processes", "note", "TEXT")
    ensure_column(conn, "processes", "created_at", "TEXT")
    ensure_column(conn, "processes", "updated_at", "TEXT")
    ensure_column(conn, "products", "quantity", "INTEGER NOT NULL DEFAULT 1")
    ensure_column(conn, "products", "due_date", "TEXT")
    ensure_column(conn, "products", "note", "TEXT")
    ensure_column(conn, "products", "created_at", "TEXT")
    ensure_column(conn, "products", "status", "TEXT NOT NULL DEFAULT '進行中'")
    ensure_column(conn, "products", "is_sample", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(conn, "products", "product_name", "TEXT")
    ensure_column(conn, "products", "job_no", "TEXT")
    ensure_column(conn, "products", "product_code", "TEXT")
    ensure_column(conn, "products", "material_plan_date", "TEXT")
    ensure_column(conn, "products", "material_actual_date", "TEXT")
    ensure_column(conn, "products", "material_arrival_date", "TEXT")
    ensure_column(conn, "products", "qr_code_value", "TEXT")
    ensure_column(conn, "products", "updated_at", "TEXT")
    ensure_column(conn, "products", "is_cancelled", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(conn, "products", "cancelled_at", "TEXT")
    ensure_column(conn, "products", "cancelled_by", "INTEGER")
    ensure_column(conn, "products", "cancel_reason", "TEXT")
    ensure_products_unique_scope(conn)
    conn.execute("UPDATE products SET status = '進行中' WHERE status IS NULL OR status = ''")
    conn.execute("UPDATE users SET login_id = employee_no WHERE (login_id IS NULL OR login_id = '') AND employee_no IS NOT NULL")
    conn.execute("UPDATE products SET created_at = datetime('now', 'localtime') WHERE created_at IS NULL OR created_at = ''")
    conn.execute("UPDATE products SET is_sample = 1 WHERE product_no IN ('A-24001', 'B-24012', 'C-24021')")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_products_status_due ON products(status, due_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_products_sample ON products(is_sample)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_products_created_at ON products(created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_products_customer ON products(customer)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_products_name ON products(name)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_operation_records_status_end ON operation_records(status, end_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_operation_records_product ON operation_records(product_id, status, end_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_operation_records_process ON operation_records(process_id, status, end_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_operation_records_machine ON operation_records(machine_id, status, end_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_operation_logs_process_time ON operation_logs(process_id, event_time)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_operation_logs_product_time ON operation_logs(product_id, event_time)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_operation_logs_stop_time ON operation_logs(event_type, event_time)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_outsource_logs_status_due ON outsource_logs(status, due_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_shipments_product ON shipments(product_id, shipped_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_logs_target ON audit_logs(target_table, target_id, created_at)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_employee_no ON users(employee_no) WHERE employee_no IS NOT NULL")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_login_id ON users(login_id) WHERE login_id IS NOT NULL")
    ensure_column(conn, "operation_records", "planned_minutes", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(conn, "operation_records", "variance_minutes", "INTEGER")
    ensure_column(conn, "operation_records", "achievement_rate", "REAL")
    ensure_column(conn, "operation_records", "is_stopped", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(conn, "operation_records", "stopped_at", "TEXT")
    ensure_column(conn, "operation_records", "stop_reason_text", "TEXT")
    ensure_column(conn, "operation_records", "user_id", "INTEGER")
    ensure_column(conn, "operation_records", "work_phase", "TEXT NOT NULL DEFAULT 'machining'")
    ensure_column(conn, "operation_logs", "user_id", "INTEGER")
    ensure_column(conn, "operation_logs", "work_phase", "TEXT NOT NULL DEFAULT 'machining'")
    ensure_column(conn, "operation_events", "user_id", "INTEGER")
    ensure_column(conn, "operation_events", "work_phase", "TEXT NOT NULL DEFAULT 'machining'")
    conn.execute(
        """
        UPDATE processes
        SET planned_minutes = CAST(ROUND(target_hours * 60) AS INTEGER)
        WHERE planned_minutes = 0 AND target_hours > 0
        """
    )
    conn.execute("UPDATE products SET job_no = product_no WHERE job_no IS NULL OR job_no = ''")
    conn.execute("UPDATE products SET product_name = name WHERE product_name IS NULL OR product_name = ''")
    conn.execute("UPDATE products SET qr_code_value = 'PRODUCT:' || id WHERE qr_code_value IS NULL OR qr_code_value = ''")
    conn.execute("UPDATE machines SET machine_code = code WHERE machine_code IS NULL OR machine_code = ''")
    conn.execute("UPDATE machines SET qr_code_value = 'MACHINE:' || id WHERE qr_code_value IS NULL OR qr_code_value = ''")
    conn.execute("UPDATE processes SET current_status = progress_status WHERE current_status IS NULL OR current_status = ''")
    conn.execute("UPDATE process_masters SET name = '外注加工' WHERE name = '外注' AND NOT EXISTS(SELECT 1 FROM process_masters WHERE name = '外注加工')")
    conn.execute("UPDATE process_masters SET display_order = 30, is_active = 0 WHERE name = '外注' AND EXISTS(SELECT 1 FROM process_masters WHERE name = '外注加工')")
    conn.execute("UPDATE processes SET name = '外注加工' WHERE name = '外注'")
    conn.execute("UPDATE processes SET process_type = CASE name WHEN '外注加工' THEN 'outsource' WHEN '外注' THEN 'outsource' WHEN '検査' THEN 'inspection' WHEN '梱包' THEN 'packing' WHEN '出荷' THEN 'shipping' ELSE 'internal' END")
    for index, process_name in enumerate(STANDARD_PROCESS_NAMES, start=1):
        conn.execute(
            """
            INSERT OR IGNORE INTO process_masters(name, standard_minutes, display_order, is_active)
            VALUES (?, 0, ?, 1)
            """,
            (process_name, index * 10),
        )
    required_process_masters = [("側面加工", 10), ("荒加工", 20), ("外注加工", 30), ("研磨", 40), ("仕上げ加工", 50), ("ワイヤー", 60), ("検査", 70), ("梱包", 80), ("出荷", 90)]
    for process_name, display_order in required_process_masters:
        conn.execute("INSERT OR IGNORE INTO process_masters(name, display_order, is_active) VALUES (?, ?, 1)", (process_name, display_order))
        conn.execute("UPDATE process_masters SET display_order=?, is_active=1 WHERE name=?", (display_order, process_name))
    pause_reason_names = ["材料待ち", "工具待ち", "工具破損", "機械トラブル", "図面確認", "品質確認", "外注待ち", "急ぎ品割込", "昼休み", "休憩", "作業者交代", "その他"]
    for pause_reason in pause_reason_names:
        conn.execute("INSERT OR IGNORE INTO pause_reasons(name, is_active) VALUES (?, 1)", (pause_reason,))
    stop_reason_names = ["機械トラブル", "機械アラーム", "工具破損", "工具交換", "寸法異常", "品質確認", "加工条件確認", "プログラム確認", "治具不具合", "ワーク不具合", "電源・エアー・設備要因", "その他"]
    for stop_reason in stop_reason_names:
        conn.execute("INSERT OR IGNORE INTO stop_reasons(name, is_active) VALUES (?, 1)", (stop_reason,))
    _seed_templates(conn)
    conn.execute(
        """
        UPDATE processes
        SET process_master_id = (
            SELECT id FROM process_masters
            WHERE process_masters.name = processes.name
        )
        WHERE process_master_id IS NULL
        """
    )
    conn.commit()
    conn.close()


def ensure_production_users():
    """Idempotently provision the approved employee directory without development data."""
    conn = get_db()
    try:
        # Retire legacy local accounts that used plain-text placeholder passwords.
        for legacy in conn.execute("SELECT id FROM users WHERE password_hash IS NULL OR password_hash NOT LIKE 'pbkdf2_sha256$%'").fetchall():
            conn.execute("UPDATE users SET password_hash=?, is_active=0, updated_at=datetime('now','localtime') WHERE id=?", (hash_password(secrets.token_urlsafe(24)), legacy["id"]))
        for employee_no, display_name, role in PRODUCTION_USERS:
            operator = conn.execute("SELECT id FROM operators WHERE code = ?", (employee_no,)).fetchone()
            if not operator:
                conn.execute("INSERT INTO operators(code, name, is_active) VALUES (?, ?, 1)", (employee_no, display_name))
                operator_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            else:
                operator_id = operator["id"]
            existing = conn.execute("SELECT * FROM users WHERE employee_no = ?", (employee_no,)).fetchone()
            if existing:
                password_hash = existing["password_hash"] or hash_password(employee_no)
                conn.execute(
                    """UPDATE users SET username=?, display_name=?, login_id=?, role=?, is_active=1,
                       password_hash=?, updated_at=datetime('now','localtime') WHERE id=?""",
                    (display_name, display_name, employee_no, role, password_hash, existing["id"]),
                )
                conn.execute("UPDATE users SET operator_id = ? WHERE id = ?", (operator_id, existing["id"]))
            else:
                conn.execute(
                    """INSERT INTO users(employee_no, login_id, username, display_name, password_hash, role, is_active)
                       VALUES (?, ?, ?, ?, ?, ?, 1)""",
                    (employee_no, employee_no, display_name, display_name, hash_password(employee_no), role),
                )
                conn.execute("UPDATE users SET operator_id = ? WHERE employee_no = ?", (operator_id, employee_no))
        conn.commit()
    finally:
        conn.close()


def ensure_standard_processes():
    conn = get_db()
    conn.execute("UPDATE processes SET name = '仕上げ加工' WHERE name = '仕上げ'")
    conn.execute("UPDATE processes SET name = '研磨' WHERE name IN ('研削', '研磨加工')")
    conn.execute("UPDATE process_masters SET name = '外注加工' WHERE name = '外注' AND NOT EXISTS(SELECT 1 FROM process_masters WHERE name = '外注加工')")
    conn.execute("UPDATE process_masters SET display_order = 30, is_active = 0 WHERE name = '外注' AND EXISTS(SELECT 1 FROM process_masters WHERE name = '外注加工')")
    conn.execute("UPDATE processes SET name = '外注加工' WHERE name = '外注'")
    conn.execute(
        """
        UPDATE processes
        SET process_master_id = (SELECT id FROM process_masters WHERE name = '外注加工')
        WHERE name = '外注加工'
          AND EXISTS(SELECT 1 FROM process_masters WHERE name = '外注加工')
          AND (
              process_master_id IS NULL
              OR process_master_id IN (SELECT id FROM process_masters WHERE name = '外注')
          )
        """
    )
    required_process_masters = [
        ("側面加工", 10),
        ("荒加工", 20),
        ("外注加工", 30),
        ("研磨", 40),
        ("仕上げ加工", 50),
        ("ワイヤー", 60),
        ("検査", 70),
        ("梱包", 80),
        ("出荷", 90),
    ]
    for process_name, display_order in required_process_masters:
        conn.execute(
            """
            INSERT OR IGNORE INTO process_masters(name, display_order, is_active)
            VALUES (?, ?, 1)
            """,
            (process_name, display_order),
        )
        conn.execute(
            "UPDATE process_masters SET display_order = ?, is_active = 1 WHERE name = ?",
            (display_order, process_name),
        )
    for index, process_name in enumerate(STANDARD_PROCESS_NAMES, start=1):
        conn.execute(
            """
            INSERT OR IGNORE INTO process_masters(name, display_order, is_active)
            VALUES (?, ?, 1)
            """,
            (process_name, index * 10),
        )
    machines = {
        row["code"]: row["id"]
        for row in conn.execute("SELECT id, code FROM machines")
    }
    defaults = {
        "荒加工": machines.get("MC-01"),
        "研磨": machines.get("GR-01"),
        "仕上げ加工": machines.get("MC-02"),
        "検査": None,
        "出荷": None,
    }
    products = conn.execute("SELECT id FROM products WHERE is_active = 1").fetchall()
    for product in products:
        existing = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM processes WHERE product_id = ?",
                (product["id"],),
            )
        }
        used_process_numbers = {
            row["process_no"]
            for row in conn.execute(
                "SELECT process_no FROM processes WHERE product_id = ?",
                (product["id"],),
            )
        }
        for index, process_name in enumerate(STANDARD_PROCESS_NAMES, start=1):
            if process_name in existing:
                continue
            process_no = index * 10
            while process_no in used_process_numbers:
                process_no += 10
            used_process_numbers.add(process_no)
            conn.execute(
                """
                INSERT INTO processes(
                    product_id, process_master_id, process_no, name, target_hours,
                    planned_minutes, default_machine_id, progress_status
                )
                VALUES (
                    ?,
                    (SELECT id FROM process_masters WHERE name = ?),
                    ?,
                    ?,
                    0,
                    COALESCE((SELECT standard_minutes FROM process_masters WHERE name = ?), 0),
                    ?,
                    'not_started'
                )
                """,
                (product["id"], process_name, process_no, process_name, process_name, defaults[process_name]),
            )
    conn.execute(
        """
        UPDATE processes
        SET process_master_id = (
            SELECT id FROM process_masters
            WHERE process_masters.name = processes.name
        )
        WHERE process_master_id IS NULL
        """
    )
    conn.commit()
    conn.close()


def sync_process_progress_from_records():
    conn = get_db()
    conn.execute(
        """
        UPDATE processes
        SET progress_status = 'in_progress',
            started_at = COALESCE(
                started_at,
                (SELECT MIN(start_at) FROM operation_records WHERE process_id = processes.id)
            )
        WHERE EXISTS (
            SELECT 1 FROM operation_records
            WHERE process_id = processes.id AND status = 'running'
        )
        """
    )
    conn.execute(
        """
        UPDATE processes
        SET progress_status = 'completed',
            started_at = COALESCE(
                started_at,
                (SELECT MIN(start_at) FROM operation_records WHERE process_id = processes.id)
            ),
            completed_at = COALESCE(
                completed_at,
                (SELECT MAX(end_at) FROM operation_records WHERE process_id = processes.id AND status = 'stopped')
            )
        WHERE NOT EXISTS (
            SELECT 1 FROM operation_records
            WHERE process_id = processes.id AND status = 'running'
        )
          AND EXISTS (
            SELECT 1 FROM operation_records
            WHERE process_id = processes.id AND status = 'stopped'
        )
        """
    )
    conn.commit()
    conn.close()


def seed_db():
    conn = get_db()
    machine_count = conn.execute("SELECT COUNT(*) FROM machines").fetchone()[0]
    if machine_count:
        conn.close()
        return

    today = date.today()
    monday = today - timedelta(days=today.weekday())

    machines = [
        ("MC-1", "荒加工機A-01", "サンプルメーカー", "A-MODEL-01", "切削加工", 5200, 10, "標準プラン用サンプル主力機"),
        ("MC-2", "仕上げ加工機S-01", "サンプルメーカー", "S-MODEL-01", "切削加工", 5200, 20, "仕上加工向け"),
        ("NC-01", "側面加工機Y-01", "サンプルメーカー", "Y-MODEL-01", "側面加工", 4800, 30, "丸物加工"),
        ("GR-01", "研磨機G-01", "サンプルメーカー", "G-MODEL-01", "研磨", 4300, 40, "平面研磨"),
        ("QC-01", "検査端末Q-01", "サンプルメーカー", "Q-MODEL-01", "検査", 3600, 50, "三次元測定"),
    ]
    operators = [
        ("OP-01", "作業者サンプル01"),
        ("OP-02", "作業者サンプル02"),
        ("OP-03", "作業者サンプル03"),
        ("OP-04", "作業者サンプル04"),
        ("OP-05", "作業者サンプル05"),
    ]
    process_masters = [
        ("荒加工", "切削", 150, 10, "素材から大まかな形状を加工", 1),
        ("仕上げ加工", "切削", 120, 20, "寸法精度を出す加工", 1),
        ("研磨", "研磨", 90, 30, "面精度を整える加工", 1),
        ("検査", "品質", 45, 40, "寸法・外観検査", 1),
        ("出荷", "出荷", 30, 50, "梱包と出荷準備", 1),
    ]
    product_defs = [
        ("DM-26001", "油圧バルブボディ", "サンプル工業A", 8, monday + timedelta(days=4), "進行中", 11.5),
        ("DM-26002", "搬送ロボット用ブラケット", "サンプル製作所B", 16, monday + timedelta(days=5), "進行中", 8.5),
        ("DM-26003", "半導体治具プレート", "サンプル精機C", 6, monday + timedelta(days=3), "進行中", 9.0),
        ("DM-26004", "食品包装機シャフト", "サンプル機械D", 24, monday + timedelta(days=6), "保留", 6.0),
        ("DM-26005", "検査装置ベース", "サンプル部品E", 4, monday + timedelta(days=2), "進行中", 10.0),
        ("DM-26006", "モーターマウント", "サンプル工業A", 20, monday + timedelta(days=7), "進行中", 7.0),
        ("DM-26007", "試作カムプレート", "サンプル製作所B", 3, monday + timedelta(days=1), "完了", 5.0),
        ("DM-26008", "高精度スペーサー", "サンプル精機C", 40, monday + timedelta(days=8), "進行中", 4.0),
        ("DM-26009", "ポンプハウジング", "サンプル機械D", 10, monday + timedelta(days=9), "進行中", 8.0),
        ("DM-26010", "位置決めブロック", "サンプル部品E", 18, monday - timedelta(days=1), "進行中", 6.5),
        ("DM-26011", "量産前確認治具", "サンプル工業A", 2, monday + timedelta(days=10), "保留", 4.0),
        ("DM-26012", "メンテナンス用交換部品", "社内サンプル", 12, monday + timedelta(days=11), "進行中", 5.5),
    ]

    conn.executemany(
        """
        INSERT INTO machines(code, name, manufacturer, model, category, hourly_rate, display_order, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        machines,
    )
    conn.executemany("INSERT INTO operators(code, name) VALUES (?, ?)", operators)
    conn.executemany(
        """
        INSERT INTO process_masters(name, category, standard_minutes, display_order, note, is_active)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(name) DO UPDATE SET
            category = excluded.category,
            standard_minutes = excluded.standard_minutes,
            display_order = excluded.display_order,
            note = excluded.note,
            is_active = excluded.is_active
        """,
        process_masters,
    )
    conn.executemany(
        """
        INSERT INTO products(product_no, name, customer, quantity, due_date, status, target_hours, is_sample, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, 1, '切削加工MES標準プラン用サンプルデータ')
        """,
        [
            (no, name, customer, qty, due.isoformat(), status, target)
            for no, name, customer, qty, due, status, target in product_defs
        ],
    )

    product_ids = {
        row["product_no"]: row["id"]
        for row in conn.execute("SELECT id, product_no FROM products")
    }
    machine_ids = {
        row["code"]: row["id"] for row in conn.execute("SELECT id, code FROM machines")
    }
    operator_ids = {
        row["code"]: row["id"] for row in conn.execute("SELECT id, code FROM operators")
    }
    process_master_ids = {
        row["name"]: row["id"] for row in conn.execute("SELECT id, name FROM process_masters")
    }
    process_plan = [
        (10, "荒加工", 150, "MC-1"),
        (20, "仕上げ加工", 120, "MC-2"),
        (30, "研磨", 90, "GR-01"),
        (40, "検査", 45, "QC-01"),
    ]
    processes = []
    for product_no, _name, _customer, _qty, _due, status, _target in product_defs:
        for process_no, process_name, minutes, machine_code in process_plan:
            progress_status = "not_started"
            if status == "完了":
                progress_status = "completed"
            elif product_no == "DM-26010" and process_no in (10, 20):
                progress_status = "completed"
            elif product_no == "DM-26010" and process_no == 30:
                progress_status = "delayed"
            elif product_no == "DM-26001" and process_no == 10:
                progress_status = "in_progress"
            elif status == "保留" and process_no == 10:
                progress_status = "on_hold"
            processes.append(
                (
                    product_ids[product_no],
                    process_master_ids[process_name],
                    process_no,
                    process_name,
                    minutes / 60,
                    minutes,
                    machine_ids[machine_code],
                    progress_status,
                )
            )
    conn.executemany(
        """
        INSERT INTO processes(
            product_id, process_master_id, process_no, name, target_hours,
            planned_minutes, default_machine_id, progress_status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        processes,
    )

    process_ids = {
        (row["product_no"], row["process_no"]): row["id"]
        for row in conn.execute(
            """
            SELECT pr.id, p.product_no, pr.process_no
            FROM processes pr
            JOIN products p ON p.id = pr.product_id
            """
        )
    }
    schedules = []
    statuses = ["completed", "in_progress", "not_started", "delayed", "on_hold"]
    for product_index, (product_no, *_rest) in enumerate(product_defs):
        base_day = monday + timedelta(days=product_index % 5)
        for step_index, (process_no, _process_name, minutes, machine_code) in enumerate(process_plan):
            start_at = datetime.combine(base_day + timedelta(days=step_index // 2), time(8 + (step_index % 2) * 3, 15))
            end_at = start_at + timedelta(minutes=minutes)
            schedule_status = statuses[(product_index + step_index) % len(statuses)]
            if product_no == "DM-26007":
                schedule_status = "completed"
            if product_no == "DM-26010" and process_no == 30:
                schedule_status = "delayed"
            schedules.append(
                (
                    product_ids[product_no],
                    process_ids[(product_no, process_no)],
                    machine_ids[machine_code],
                    operator_ids[f"OP-0{(product_index + step_index) % 5 + 1}"],
                    start_at.strftime("%Y-%m-%d %H:%M:%S"),
                    end_at.strftime("%Y-%m-%d %H:%M:%S"),
                    "サンプル予定",
                    schedule_status,
                )
            )
    conn.executemany(
        """
        INSERT INTO machine_schedules(
            product_id, process_id, machine_id, operator_id,
            planned_start_at, planned_end_at, note, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        schedules,
    )

    stopped_records = [
        ("DM-26007", 10, "MC-1", "OP-01", monday - timedelta(days=3), time(8, 10), 145, 150, "予定内完了"),
        ("DM-26007", 20, "MC-2", "OP-02", monday - timedelta(days=3), time(11, 0), 118, 120, "良好"),
        ("DM-26007", 30, "GR-01", "OP-03", monday - timedelta(days=2), time(9, 0), 96, 90, "砥石交換あり"),
        ("DM-26007", 40, "QC-01", "OP-04", monday - timedelta(days=2), time(13, 0), 42, 45, "出荷前検査完了"),
        ("DM-26010", 10, "MC-1", "OP-02", monday - timedelta(days=1), time(8, 20), 168, 150, "素材硬度高め"),
        ("DM-26010", 20, "MC-2", "OP-05", monday - timedelta(days=1), time(13, 0), 132, 120, "寸法確認追加"),
        ("DM-26003", 10, "MC-1", "OP-03", monday, time(8, 15), 140, 150, "前倒し完了"),
        ("DM-26005", 10, "MC-1", "OP-04", monday, time(13, 15), 155, 150, "通常"),
    ]
    operation_records = []
    operation_events = []
    for product_no, process_no, machine_code, operator_code, start_day, start_time, actual_minutes, planned_minutes, note in stopped_records:
        start_at = datetime.combine(start_day, start_time)
        end_at = start_at + timedelta(minutes=actual_minutes)
        variance = actual_minutes - planned_minutes
        rate = round((planned_minutes / actual_minutes) * 100, 1) if actual_minutes else None
        operation_records.append(
            (
                machine_ids[machine_code],
                product_ids[product_no],
                process_ids[(product_no, process_no)],
                operator_ids[operator_code],
                start_at.strftime("%Y-%m-%d %H:%M:%S"),
                end_at.strftime("%Y-%m-%d %H:%M:%S"),
                actual_minutes,
                planned_minutes,
                variance,
                rate,
                "stopped",
                "サンプル実績開始",
                note,
            )
        )
        operation_events.append(
            (
                machine_ids[machine_code],
                product_ids[product_no],
                process_ids[(product_no, process_no)],
                operator_ids[operator_code],
                "run_stop",
                note,
                end_at.strftime("%Y-%m-%d %H:%M:%S"),
            )
        )
    running_start = datetime.now() - timedelta(minutes=72)
    operation_records.append(
        (
            machine_ids["MC-1"],
            product_ids["DM-26001"],
            process_ids[("DM-26001", 10)],
            operator_ids["OP-01"],
            running_start.strftime("%Y-%m-%d %H:%M:%S"),
            None,
            None,
            150,
            None,
            None,
            "running",
            "標準プラン用の稼働中サンプルデータ",
            None,
        )
    )
    operation_events.extend(
        [
            (machine_ids["MC-1"], product_ids["DM-26001"], process_ids[("DM-26001", 10)], operator_ids["OP-01"], "run_start", "標準プラン用の稼働中サンプルデータ", running_start.strftime("%Y-%m-%d %H:%M:%S")),
            (machine_ids["GR-01"], product_ids["DM-26010"], process_ids[("DM-26010", 30)], operator_ids["OP-03"], "alarm_start", "納期遅延リスク: 砥石交換待ち", (datetime.now() - timedelta(minutes=38)).strftime("%Y-%m-%d %H:%M:%S")),
            (machine_ids["QC-01"], product_ids["DM-26003"], process_ids[("DM-26003", 40)], operator_ids["OP-04"], "setup_start", "検査治具段取り中", (datetime.now() - timedelta(minutes=24)).strftime("%Y-%m-%d %H:%M:%S")),
        ]
    )
    conn.executemany(
        """
        INSERT INTO operation_records(
            machine_id, product_id, process_id, operator_id, start_at, end_at,
            duration_minutes, planned_minutes, variance_minutes, achievement_rate,
            status, start_note, stop_note
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        operation_records,
    )
    conn.executemany(
        """
        INSERT INTO operation_events(
            machine_id, product_id, process_id, operator_id, event_type, note, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        operation_events,
    )
    conn.commit()
    conn.close()
