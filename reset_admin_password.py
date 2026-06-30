"""Safely restore the emergency administrator account without touching MES data."""
from app.database import ensure_production_users, get_db, hash_password, init_db


EMPLOYEE_NO = "000"
LOGIN_ID = "000"
DISPLAY_NAME = "システム管理者"
TEMPORARY_PASSWORD = "000"


def main():
    init_db()
    ensure_production_users()
    conn = get_db()
    try:
        row = conn.execute("SELECT id FROM users WHERE employee_no = ? OR login_id = ?", (EMPLOYEE_NO, LOGIN_ID)).fetchone()
        if row:
            conn.execute(
                """UPDATE users SET employee_no=?, login_id=?, username=?, display_name=?,
                   password_hash=?, role='system_admin', is_active=1, updated_at=datetime('now','localtime') WHERE id=?""",
                (EMPLOYEE_NO, LOGIN_ID, DISPLAY_NAME, DISPLAY_NAME, hash_password(TEMPORARY_PASSWORD), row["id"]),
            )
        else:
            conn.execute(
                """INSERT INTO users(employee_no, login_id, username, display_name, password_hash, role, is_active)
                   VALUES (?, ?, ?, ?, ?, 'system_admin', 1)""",
                (EMPLOYEE_NO, LOGIN_ID, DISPLAY_NAME, DISPLAY_NAME, hash_password(TEMPORARY_PASSWORD)),
            )
        conn.commit()
        print("system administrator account restored. login_id=000 temporary_password=000")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
