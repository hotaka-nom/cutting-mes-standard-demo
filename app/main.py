import csv
import calendar
import base64
import hashlib
import hmac
import io
import json
import logging
import math
import os
import re
import sqlite3
import sys
from base64 import b64encode
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .database import (
    BASE_DIR,
    STANDARD_PROCESS_NAMES,
    ensure_material_arrival_date,
    ensure_product_cancel_columns,
    ensure_process_cancel_columns,
    ensure_process_machine_links,
    ensure_operator_candidate_schema,
    ensure_reason_master_schema,
    ensure_role_master_schema,
    ensure_postgres_standard_processes,
    ensure_standard_processes,
    ensure_production_users,
    get_db,
    hash_password,
    init_db,
    is_postgres,
    seed_db,
    sync_process_progress_from_records,
    verify_password,
)

app = FastAPI(title="切削加工MES スタンダードプラン")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
templates.env.filters["display_name"] = lambda value: (value or "").replace(" ", "").replace("　", "")
SESSION_SECRET = os.getenv("MES_SESSION_SECRET", "change-this-before-external-deployment").encode("utf-8")
SESSION_COOKIE = "mes_session"
SESSION_MAX_AGE_SECONDS = 60 * 60 * 12

LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)
STARTUP_LOG_PATH = LOG_DIR / "app_startup.log"
startup_logger = logging.getLogger("app_startup")
if not startup_logger.handlers:
    startup_logger.setLevel(logging.INFO)
    startup_formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    startup_file_handler = logging.FileHandler(STARTUP_LOG_PATH, encoding="utf-8")
    startup_file_handler.setFormatter(startup_formatter)
    startup_logger.addHandler(startup_file_handler)

SUMMARY_LOG_PATH = BASE_DIR / "summary_debug.log"
summary_logger = logging.getLogger("summary_debug")
if not summary_logger.handlers:
    summary_logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    file_handler = logging.FileHandler(SUMMARY_LOG_PATH, encoding="utf-8")
    file_handler.setFormatter(formatter)
    summary_logger.addHandler(file_handler)
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    summary_logger.addHandler(stream_handler)


def csv_response(output: io.StringIO, filename: str) -> Response:
    csv_bytes = output.getvalue().encode("utf-8-sig")
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"; filename*=UTF-8\'\'{filename}'
    }
    return Response(content=csv_bytes, media_type="text/csv; charset=utf-8", headers=headers)


EVENT_LABELS = {
    "setup_start": "段取り中",
    "setup_end": "停止中",
    "run_start": "稼働中",
    "run_stop": "停止中",
    "alarm_start": "異常停止",
    "alarm_end": "停止中",
}

ACTIVE_EVENTS = {"setup_start", "run_start", "alarm_start"}
PROCESS_STATUS_LABELS = {
    "not_started": "未着手",
    "in_progress": "進行中",
    "completed": "完了",
    "delayed": "遅延",
    "on_hold": "保留",
}
PROCESS_STATUS_CLASSES = {
    "not_started": "not-started",
    "in_progress": "in-progress",
    "completed": "completed",
    "delayed": "delayed",
    "on_hold": "on-hold",
}
MES_STATUS_LABELS = {
    "not_started": "未着手", "setup_running": "段取り中", "setup_finished": "段取り完了",
    "processing": "加工中", "paused": "中断中", "finished": "完了",
    "stopped": "停止中",
    "outsource_waiting": "外注待ち", "outsourcing": "外注中", "outsource_returned": "外注戻り",
    "inspection_waiting": "検査待ち", "packing_waiting": "梱包待ち", "shipping_waiting": "出荷待ち",
    "shipped": "出荷済み", "in_progress": "進行中", "completed": "完了",
    "delayed": "遅延", "on_hold": "保留",
}
MES_STATUS_CLASSES = {
    "not_started": "not-started", "setup_running": "on-hold", "setup_finished": "in-progress",
    "processing": "in-progress", "paused": "delayed", "finished": "completed",
    "stopped": "stopped",
    "outsource_waiting": "on-hold", "outsourcing": "in-progress", "outsource_returned": "completed",
    "inspection_waiting": "on-hold", "packing_waiting": "on-hold", "shipping_waiting": "on-hold",
    "shipped": "completed", "in_progress": "in-progress", "completed": "completed",
    "delayed": "delayed", "on_hold": "on-hold",
}
PROCESS_STATUS_LABELS.update({"cancelled": "取消済み"})
PROCESS_STATUS_CLASSES.update({"cancelled": "canceled"})
MES_STATUS_LABELS.update({"cancelled": "取消済み"})
MES_STATUS_CLASSES.update({"cancelled": "canceled"})
PROTECTED_ROLE_KEYS = {"system_admin", "worker"}
ROLE_PERMISSION_CATALOG = [
    ("dashboard.view", "ダッシュボード閲覧"),
    ("products.view", "工番一覧閲覧"),
    ("products.create", "工番新規登録"),
    ("products.edit", "工番編集"),
    ("products.delete", "工番削除"),
    ("products.cancel", "工番取消"),
    ("processes.edit", "工程編集"),
    ("processes.delete", "工程削除"),
    ("schedules.view", "ガント閲覧"),
    ("schedules.edit", "ガント編集"),
    ("records.view", "イベント実績閲覧"),
    ("summary.view", "実績集計閲覧"),
    ("shipments.view", "出荷管理閲覧"),
    ("shipments.edit", "出荷管理編集"),
    ("outsource.view", "外注管理閲覧"),
    ("outsource.edit", "外注管理編集"),
    ("masters.users.view", "ユーザー管理閲覧"),
    ("masters.users.edit", "ユーザー管理編集"),
    ("masters.roles.view", "ロール管理閲覧"),
    ("masters.roles.edit", "ロール管理編集"),
    ("masters.reasons.view", "理由マスタ閲覧"),
    ("masters.reasons.edit", "理由マスタ編集"),
    ("system.settings", "システム設定"),
]
ROLE_LEVELS = {"worker": 1, "office": 2, "manager": 3, "factory_manager": 3, "admin": 4, "system_admin": 4, "president": 4}
PRODUCT_STATUSES = {"進行中", "完了", "保留", "キャンセル"}
PRODUCT_STATUS_CLASSES = {
    "進行中": "product-in-progress",
    "完了": "product-completed",
    "保留": "product-on-hold",
    "キャンセル": "product-canceled",
}
PRODUCT_STATUS_FILTERS = {
    "active_hold": ("進行中", "保留"),
    "in_progress": ("進行中",),
    "completed": ("完了",),
    "on_hold": ("保留",),
    "canceled": ("キャンセル",),
    "all": None,
}
WORK_PHASE_LABELS = {
    "setup": "段取り",
    "machining": "加工",
}
MACHINE_GROUPS = {
    "all": {"label": "全部", "prefix": ""},
    "A": {"label": "荒加工", "prefix": "A"},
    "G": {"label": "研磨", "prefix": "G"},
    "S": {"label": "仕上げ", "prefix": "S"},
    "W": {"label": "ワイヤー", "prefix": "W"},
    "Y": {"label": "側面", "prefix": "Y"},
}
PROCESS_MASTER_ALIASES = {
    "荒": "荒加工",
    "外注": "外注加工",
    "外注加工": "外注加工",
    "研磨加工": "研磨",
    "仕上げ": "仕上げ加工",
    "ワイヤー加工": "ワイヤー",
}
STANDARD_PROCESS_SQL = "'" + "','".join(STANDARD_PROCESS_NAMES) + "'"
STANDARD_PROCESS_ORDER_SQL = " ".join(
    f"WHEN '{name}' THEN {index}"
    for index, name in enumerate(STANDARD_PROCESS_NAMES, start=1)
)


def normalize_process_numbers_from_master():
    """Correct legacy process numbers without deleting process or event data."""
    conn = get_db()
    corrected = 0
    try:
        mismatches = conn.execute(
            """SELECT p.id, p.product_id, p.process_no, pm.display_order
               FROM processes p
               JOIN process_masters pm ON pm.id = p.process_master_id
               WHERE p.process_master_id IS NOT NULL
                 AND pm.display_order > 0
                 AND p.process_no <> pm.display_order"""
        ).fetchall()

        mismatch_ids = {row["id"] for row in mismatches}
        unsafe = []
        for row in mismatches:
            collision = conn.execute(
                """SELECT id FROM processes
                   WHERE product_id = ? AND process_no = ? AND id <> ? LIMIT 1""",
                (row["product_id"], row["display_order"], row["id"]),
            ).fetchone()
            if collision and collision["id"] not in mismatch_ids:
                unsafe.append(row)

        if unsafe:
            startup_logger.warning(
                "process number normalization skipped corrected=0 skipped=%s reason=final_number_collision",
                len(unsafe),
            )
            return

        # A temporary unique negative number permits safe swaps such as 10 -> 20,
        # 20 -> 40, and 40 -> 70 within the same work order.
        for row in mismatches:
            conn.execute("UPDATE processes SET process_no = ? WHERE id = ?", (-row["id"], row["id"]))
        for row in mismatches:
            conn.execute(
                "UPDATE processes SET process_no = ? WHERE id = ?",
                (row["display_order"], row["id"]),
            )
            corrected += 1
        conn.commit()
        startup_logger.info(
            "process number normalization corrected=%s skipped=0",
            corrected,
        )
    except Exception:
        conn.rollback()
        startup_logger.exception("process number normalization failed")
        raise
    finally:
        conn.close()


def reconcile_process_master_links():
    """Link legacy processes to process_masters and align no/name without deleting rows."""
    conn = get_db()
    updated = 0
    skipped = []
    try:
        masters = conn.execute("SELECT id, name, display_order FROM process_masters WHERE is_active = 1").fetchall()
        by_name = {row["name"]: row for row in masters}
        rows_to_fix = conn.execute(
            """
            SELECT pr.id, pr.product_id, pr.process_no, pr.name, pr.process_master_id,
                   pm.name AS master_name, pm.display_order AS master_order
            FROM processes pr
            LEFT JOIN process_masters pm ON pm.id = pr.process_master_id
            ORDER BY pr.product_id, pr.process_no, pr.id
            """
        ).fetchall()
        plans = []
        for row in rows_to_fix:
            master = None
            if row["process_master_id"] and row["master_name"]:
                master = {"id": row["process_master_id"], "name": row["master_name"], "display_order": row["master_order"]}
            else:
                target_name = PROCESS_MASTER_ALIASES.get(row["name"], row["name"])
                master_row = by_name.get(target_name)
                if master_row:
                    master = dict(master_row)
            if not master:
                skipped.append(dict(row))
                continue
            new_no = int(master["display_order"] or row["process_no"])
            if row["process_master_id"] != master["id"] or row["process_no"] != new_no or row["name"] != master["name"]:
                plans.append((row, master, new_no))

        plan_ids = {row["id"] for row, _master, _new_no in plans}
        for row, master, new_no in plans:
            collision = conn.execute(
                """
                SELECT id FROM processes
                WHERE product_id = ? AND process_no = ? AND id <> ?
                LIMIT 1
                """,
                (row["product_id"], new_no, row["id"]),
            ).fetchone()
            if collision and collision["id"] not in plan_ids:
                skipped.append({**dict(row), "reason": "process_no_collision", "target_no": new_no, "collision_id": collision["id"]})
                continue
            conn.execute("UPDATE processes SET process_no = ? WHERE id = ?", (-row["id"], row["id"]))

        for row, master, new_no in plans:
            current = conn.execute("SELECT process_no FROM processes WHERE id = ?", (row["id"],)).fetchone()
            if current and current["process_no"] == -row["id"]:
                conn.execute(
                    """
                    UPDATE processes
                    SET process_master_id = ?, process_no = ?, name = ?, updated_at = datetime('now','localtime')
                    WHERE id = ?
                    """,
                    (master["id"], new_no, master["name"], row["id"]),
                )
                updated += 1
        conn.commit()
        startup_logger.info("process master reconciliation updated=%s skipped=%s", updated, skipped)
    except Exception:
        conn.rollback()
        startup_logger.exception("process master reconciliation failed")
        raise
    finally:
        conn.close()


def log_duplicate_product_processes():
    conn = get_db()
    try:
        duplicates = conn.execute(
            """
            SELECT p.customer, p.product_no, p.name AS product_name,
                   pr.product_id, pr.process_no, COUNT(*) AS duplicate_count,
                   GROUP_CONCAT(pr.id) AS process_ids
            FROM processes pr
            JOIN products p ON p.id = pr.product_id
            WHERE pr.process_no IS NOT NULL
            GROUP BY p.customer, p.product_no, p.name, pr.product_id, pr.process_no
            HAVING COUNT(*) > 1
            ORDER BY p.customer, p.product_no, p.name, pr.process_no
            """
        ).fetchall()
        if duplicates:
            startup_logger.warning(
                "duplicate processes detected count=%s details=%s",
                len(duplicates),
                [dict(row) for row in duplicates],
            )
        else:
            startup_logger.info("duplicate processes detected count=0")
    finally:
        conn.close()


def work_phase_label(value: str | None):
    return WORK_PHASE_LABELS.get(value or "machining", "加工")


def valid_work_phase(value: str | None):
    return value if value in WORK_PHASE_LABELS else "machining"


def calculate_record_minutes(conn, record, end_at: datetime):
    start_at = datetime.fromisoformat(record["start_at"])
    elapsed_minutes = math.ceil(max(0, (end_at - start_at).total_seconds()) / 60)
    logs = conn.execute(
        """
        SELECT event_type, event_time
        FROM operation_logs
        WHERE process_id = ?
          AND machine_id = ?
          AND datetime(event_time) >= datetime(?)
          AND datetime(event_time) <= datetime(?)
          AND event_type IN ('stop_start', 'stop_resume')
        ORDER BY datetime(event_time), id
        """,
        (
            record["process_id"],
            record["machine_id"],
            record["start_at"],
            end_at.strftime("%Y-%m-%d %H:%M:%S"),
        ),
    ).fetchall()
    stop_started_at = None
    stop_minutes = 0
    for log in logs:
        event_time = datetime.fromisoformat(log["event_time"])
        if log["event_type"] == "stop_start":
            stop_started_at = event_time
        elif log["event_type"] == "stop_resume" and stop_started_at:
            stop_minutes += math.ceil(max(0, (event_time - stop_started_at).total_seconds()) / 60)
            stop_started_at = None
    if stop_started_at:
        stop_minutes += math.ceil(max(0, (end_at - stop_started_at).total_seconds()) / 60)
    return max(0, elapsed_minutes - stop_minutes)


@app.on_event("startup")
def on_startup():
    startup_logger.info("FastAPI startup begin")
    startup_logger.info("Python version: %s", sys.version.replace("\n", " "))
    try:
        conn = get_db()
        conn.execute("SELECT 1").fetchone()
        conn.close()
        startup_logger.info("DB connection result: ok")
    except Exception:
        startup_logger.exception("DB connection result: failed")
        raise

    try:
        if is_postgres():
            startup_logger.info("PostgreSQL mode: using migrated schema; SQLite init is skipped")
            ensure_material_arrival_date()
            ensure_product_cancel_columns()
            ensure_process_cancel_columns()
            ensure_role_master_schema()
            ensure_reason_master_schema()
            ensure_postgres_standard_processes()
            ensure_process_machine_links()
            ensure_operator_candidate_schema()
        else:
            init_db()
            ensure_material_arrival_date()
            ensure_product_cancel_columns()
            ensure_process_cancel_columns()
            ensure_role_master_schema()
            ensure_reason_master_schema()
            ensure_production_users()
            ensure_operator_candidate_schema()
            if os.getenv("MES_SEED_DEMO", "0") == "1":
                seed_db()
                startup_logger.info("Development seed result: enabled by MES_SEED_DEMO=1")
            else:
                startup_logger.info("Development seed result: disabled")
            ensure_standard_processes()
            reconcile_process_master_links()
            normalize_process_numbers_from_master()
            ensure_process_machine_links()
        log_duplicate_product_processes()
        sync_process_progress_from_records()
        startup_logger.info("FastAPI startup result: ok")
    except Exception:
        startup_logger.exception("FastAPI startup result: failed")
        raise


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/healthz")
def healthz():
    return {"status": "ok", "app": "machine-mes"}


def session_token(user_id: int):
    expires_at = int(datetime.now().timestamp()) + SESSION_MAX_AGE_SECONDS
    payload = f"{user_id}.{expires_at}"
    signature = hmac.new(SESSION_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}.{signature}".encode("utf-8")).decode("ascii")


def session_user_id(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8")
        user_id_text, expires_text, signature = raw.split(".", 2)
        payload = f"{user_id_text}.{expires_text}"
        expected = hmac.new(SESSION_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected) or int(expires_text) < int(datetime.now().timestamp()):
            return None
        return int(user_id_text)
    except (ValueError, UnicodeDecodeError):
        return None


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    if path.startswith("/static") or path in {"/login", "/logout", "/health", "/healthz"}:
        return await call_next(request)
    user_id = session_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)
    user_rows = rows("SELECT * FROM users WHERE id = ? AND is_active = 1", (user_id,))
    if not user_rows:
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE)
        return response
    request.state.user = dict(user_rows[0])
    role = request.state.user["role"]
    if role == "worker":
        if path in ("/", "/dashboard", "/smartphone", "/qr", "/gantt", "/machine-gantt", "/product-gantt"):
            return RedirectResponse("/mobile", status_code=303)
        worker_read_paths = ("/products", "/schedules", "/gantt", "/records")
        allowed = path.startswith("/mobile") or path.startswith("/tablet") or (request.method == "GET" and path.startswith(worker_read_paths) and path != "/records.csv")
        if not allowed or path.startswith("/qr/") or path.endswith("/qr") or path.endswith("/edit"):
            return HTMLResponse("権限がありません。", status_code=403)
    if role == "office" and (path.startswith("/masters") or path.startswith("/schedules") or path.startswith("/gantt") or path.startswith("/records") or path.startswith("/summary") or path.startswith("/reports")):
        return HTMLResponse("権限がありません。", status_code=403)
    manager_editable_master_paths = ("/masters/process-machine-links", "/masters/process-operator-links")
    manager_master_write = request.method != "GET" and path.startswith("/masters") and not path.startswith(manager_editable_master_paths)
    if role == "manager" and (path.startswith("/masters/users") or path.startswith("/masters/roles") or path.startswith("/masters/reasons") or manager_master_write):
        return HTMLResponse("権限がありません。", status_code=403)
    return await call_next(request)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: str = ""):
    return templates.TemplateResponse("login.html", {"request": request, "error": error})


@app.post("/login")
def login(username: str = Form(...), password: str = Form(...)):
    login_value = username.strip()
    normalized = login_value.replace(" ", "").replace("　", "")
    users = rows("""SELECT * FROM users WHERE is_active = 1 AND (
                    login_id = ? OR employee_no = ? OR username = ?
                    OR replace(replace(username, ' ', ''), '　', '') = ?)
                 ORDER BY id LIMIT 1""", (login_value, login_value, login_value, normalized))
    found = users[0] if users else None
    verified = bool(found and verify_password(password, found["password_hash"]))
    startup_logger.info("login attempt id=%s found=%s active=%s role=%s hash=%s verified=%s", login_value, bool(found), found["is_active"] if found else None, found["role"] if found else None, bool(found and found["password_hash"]), verified)
    if not verified:
        return RedirectResponse("/login?error=invalid", status_code=303)
    destination = "/mobile" if found["role"] == "worker" else "/"
    response = RedirectResponse(destination, status_code=303)
    # LANのHTTP運用でもログイン状態を保持できるよう、Secure属性は明示的に付けない。
    response.set_cookie(
        SESSION_COOKIE,
        session_token(found["id"]),
        httponly=True,
        secure=False,
        samesite="lax",
        path="/",
        max_age=SESSION_MAX_AGE_SECONDS,
    )
    return response


@app.post("/logout")
@app.get("/logout")
def logout():
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    response.delete_cookie("admin_mode")
    response.delete_cookie("mes_user_id")
    return response


def rows(sql, params=()):
    conn = get_db()
    data = conn.execute(sql, params).fetchall()
    conn.close()
    return data


def is_admin(request: Request):
    user = current_user(request)
    return bool(user and user.get("role") in ("admin", "system_admin"))


def execute(sql, params=()):
    conn = get_db()
    conn.execute(sql, params)
    conn.commit()
    conn.close()


def product_delete_related_counts(conn, product_id: int):
    process_subquery = "SELECT id FROM processes WHERE product_id = ?"
    return {
        "processes": conn.execute("SELECT COUNT(*) AS count FROM processes WHERE product_id = ?", (product_id,)).fetchone()["count"],
        "machine_schedules": conn.execute(
            f"SELECT COUNT(*) AS count FROM machine_schedules WHERE product_id = ? OR process_id IN ({process_subquery})",
            (product_id, product_id),
        ).fetchone()["count"],
        "operation_records": conn.execute(
            f"SELECT COUNT(*) AS count FROM operation_records WHERE product_id = ? OR process_id IN ({process_subquery})",
            (product_id, product_id),
        ).fetchone()["count"],
        "operation_events": conn.execute(
            f"SELECT COUNT(*) AS count FROM operation_events WHERE product_id = ? OR process_id IN ({process_subquery})",
            (product_id, product_id),
        ).fetchone()["count"],
        "operation_logs": conn.execute(
            f"SELECT COUNT(*) AS count FROM operation_logs WHERE product_id = ? OR process_id IN ({process_subquery})",
            (product_id, product_id),
        ).fetchone()["count"],
        "outsource_logs": conn.execute(
            f"SELECT COUNT(*) AS count FROM outsource_logs WHERE product_id = ? OR process_id IN ({process_subquery})",
            (product_id, product_id),
        ).fetchone()["count"],
        "shipments": conn.execute("SELECT COUNT(*) AS count FROM shipments WHERE product_id = ?", (product_id,)).fetchone()["count"],
    }


def product_delete_block_reason(counts: dict):
    if counts["operation_records"]:
        return "product_has_records"
    if counts["operation_events"]:
        return "product_has_events"
    if counts["operation_logs"]:
        return "product_has_logs"
    if counts["shipments"]:
        return "product_has_shipments"
    if counts["outsource_logs"]:
        return "product_has_outsource"
    return ""


def process_related_counts(conn, process_id: int, product_id: int):
    return {
        "machine_schedules": conn.execute(
            "SELECT COUNT(*) AS count FROM machine_schedules WHERE process_id = ?",
            (process_id,),
        ).fetchone()["count"],
        "operation_records": conn.execute(
            "SELECT COUNT(*) AS count FROM operation_records WHERE process_id = ?",
            (process_id,),
        ).fetchone()["count"],
        "operation_events": conn.execute(
            "SELECT COUNT(*) AS count FROM operation_events WHERE process_id = ?",
            (process_id,),
        ).fetchone()["count"],
        "operation_logs": conn.execute(
            "SELECT COUNT(*) AS count FROM operation_logs WHERE process_id = ?",
            (process_id,),
        ).fetchone()["count"],
        "outsource_logs": conn.execute(
            "SELECT COUNT(*) AS count FROM outsource_logs WHERE process_id = ?",
            (process_id,),
        ).fetchone()["count"],
        "shipments": conn.execute(
            "SELECT COUNT(*) AS count FROM shipments WHERE product_id = ?",
            (product_id,),
        ).fetchone()["count"],
    }


def process_delete_block_reason(counts: dict):
    if counts["machine_schedules"]:
        return "process_has_schedule"
    if counts["operation_records"]:
        return "process_has_records"
    if counts["operation_events"] or counts["operation_logs"]:
        return "process_has_events"
    if counts["outsource_logs"]:
        return "process_has_outsource"
    if counts["shipments"]:
        return "process_has_history"
    return ""


def process_has_history(counts: dict):
    return bool(
        counts["operation_records"]
        or counts["operation_events"]
        or counts["operation_logs"]
        or counts["outsource_logs"]
        or counts["shipments"]
    )


def log_process_operation(action: str, user, process, counts: dict, decision: str, error: str = ""):
    startup_logger.info(
        "process operation action=%s product_id=%s process_id=%s process_product_id=%s name=%s process_no=%s current_status=%s progress_status=%s is_cancelled=%s counts=%s user=%s decision=%s error=%s",
        action,
        process["product_id"] if process else None,
        process["id"] if process else None,
        process["product_id"] if process else None,
        process["name"] if process else None,
        process["process_no"] if process else None,
        process["current_status"] if process else None,
        process["progress_status"] if process else None,
        process["is_cancelled"] if process and "is_cancelled" in process.keys() else None,
        counts,
        (user.get("login_id") or user.get("username") or user.get("id")) if user else None,
        decision,
        error,
    )


def delete_product_cascade(conn, product_id: int, deleted_by: str, delete_reason: str):
    product = conn.execute(
        "SELECT * FROM products WHERE id = ?",
        (product_id,),
    ).fetchone()
    if not product:
        return {"ok": False, "reason": "product_missing", "counts": {}}

    counts = product_delete_related_counts(conn, product_id)
    block_reason = product_delete_block_reason(counts)
    startup_logger.info(
        "product delete check product_id=%s customer=%s job_no=%s product_name=%s counts=%s can_delete=%s reason=%s",
        product_id,
        product["customer"],
        product["product_no"],
        product["name"],
        counts,
        not bool(block_reason),
        block_reason,
    )
    if block_reason:
        return {"ok": False, "reason": block_reason, "counts": counts}

    conn.execute(
        """
        INSERT INTO product_delete_logs(deleted_by, product_no, customer, product_name, delete_reason)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            deleted_by,
            product["product_no"],
            product["customer"],
            product["name"],
            delete_reason,
        ),
    )
    process_subquery = "SELECT id FROM processes WHERE product_id = ?"
    conn.execute(
        f"""
        DELETE FROM schedule_change_logs
        WHERE schedule_id IN (
            SELECT id FROM machine_schedules
            WHERE product_id = ? OR process_id IN ({process_subquery})
        )
        """,
        (product_id, product_id),
    )
    conn.execute(
        f"DELETE FROM machine_schedules WHERE product_id = ? OR process_id IN ({process_subquery})",
        (product_id, product_id),
    )
    conn.execute("DELETE FROM processes WHERE product_id = ?", (product_id,))
    conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
    return {"ok": True, "reason": "", "counts": counts}


def get_active_record(machine_id: int):
    active = rows(
        """
        SELECT r.*, m.code AS machine_code, m.name AS machine_name,
               p.product_no, p.name AS product_name,
               pr.process_no, pr.name AS process_name,
               pr.current_status AS process_current_status,
               o.code AS operator_code, o.name AS operator_name,
               CASE r.work_phase WHEN 'setup' THEN '段取り' ELSE '加工' END AS work_phase_label
        FROM operation_records r
        JOIN machines m ON m.id = r.machine_id
        JOIN products p ON p.id = r.product_id
        JOIN processes pr ON pr.id = r.process_id
        JOIN operators o ON o.id = r.operator_id
        WHERE r.machine_id = ? AND r.status = 'running'
        ORDER BY datetime(r.start_at) DESC, r.id DESC
        LIMIT 1
        """,
        (machine_id,),
    )
    return active[0] if active else None


def format_elapsed(start_text: str | None, now: datetime) -> str:
    if not start_text:
        return "-"
    try:
        start = datetime.fromisoformat(start_text)
    except ValueError:
        return "-"
    total_seconds = max(0, int((now - start).total_seconds()))
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60
    if hours:
        return f"{hours}時間{minutes:02d}分"
    if minutes:
        return f"{minutes}分{seconds:02d}秒"
    return f"{seconds}秒"


def achievement_rate(planned_minutes: int | None, actual_minutes: int | None):
    if not planned_minutes or not actual_minutes:
        return None
    return round((planned_minutes / actual_minutes) * 100, 1)


def format_rate(rate):
    if rate is None:
        return "-"
    return f"{rate:g}%"


def format_signed_minutes(minutes):
    if minutes is None:
        return "-"
    sign = "+" if minutes > 0 else ""
    return f"{sign}{minutes}分"


def process_status_label(status: str | None):
    return PROCESS_STATUS_LABELS.get(status or "not_started", "未着手")


def process_status_class(status: str | None):
    return PROCESS_STATUS_CLASSES.get(status or "not_started", "not-started")


def product_status_class(status: str | None):
    return PRODUCT_STATUS_CLASSES.get(status or "進行中", "product-in-progress")


def mes_status_label(status: str | None):
    return MES_STATUS_LABELS.get(status or "not_started", "未着手")


def mes_status_class(status: str | None):
    return MES_STATUS_CLASSES.get(status or "not_started", "not-started")


def current_user(request: Request):
    if hasattr(request.state, "user"):
        return request.state.user
    user_id = session_user_id(request)
    if not user_id:
        return None
    found = rows(
        """SELECT u.*, o.name AS operator_name FROM users u
           LEFT JOIN operators o ON o.id = u.operator_id
           WHERE u.id = ? AND u.is_active = 1""",
        (user_id,),
    )
    return dict(found[0]) if found else None


def user_can(user, *roles: str):
    if not user:
        return False
    role = user.get("role")
    aliases = {"factory_manager": "manager", "system_admin": "admin"}
    return role in roles or aliases.get(role) in roles


def is_system_admin_user(user):
    return bool(user and user.get("role") in ("system_admin", "admin"))


def active_role_rows(include_inactive: bool = False):
    where = "" if include_inactive else "WHERE is_active = 1"
    return rows(f"SELECT * FROM roles {where} ORDER BY is_system_role DESC, role_key")


def role_exists(role_key: str):
    return bool(rows("SELECT id FROM roles WHERE role_key = ? AND is_active = 1", (role_key,)))


def active_system_admin_count(conn, exclude_user_id: int | None = None):
    params = []
    where = ["is_active = 1", "role IN ('system_admin', 'admin')"]
    if exclude_user_id is not None:
        where.append("id <> ?")
        params.append(exclude_user_id)
    return conn.execute(
        f"SELECT COUNT(*) AS count FROM users WHERE {' AND '.join(where)}",
        params,
    ).fetchone()["count"]


def safe_return_path(value: str | None, fallback: str = "/products"):
    if not value or not value.startswith("/") or value.startswith("//"):
        return fallback
    return value


def add_query_param(path: str, key: str, value: str):
    separator = "&" if "?" in path else "?"
    return f"{path}{separator}{key}={value}"


def can_manage_masters(request: Request):
    return user_can(current_user(request), "admin", "system_admin", "manager", "factory_manager", "president")


def write_audit(conn, user, action_type: str, target_table: str, target_id: int | None,
                before=None, after=None, reason: str | None = None):
    conn.execute(
        """INSERT INTO audit_logs(user_id, action_type, target_table, target_id,
                                  before_value, after_value, reason)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            user.get("id") if user else None,
            action_type,
            target_table,
            target_id,
            json.dumps(before, ensure_ascii=False, default=str) if before is not None else None,
            json.dumps(after, ensure_ascii=False, default=str) if after is not None else None,
            reason,
        ),
    )


def process_type_for_name(name: str):
    return {"外注": "outsource", "検査": "inspection", "梱包": "packing", "出荷": "shipping"}.get(name, "internal")


def compatible_progress_status(current_status: str):
    return {
        "finished": "completed", "shipped": "completed", "processing": "in_progress",
        "setup_running": "in_progress", "setup_finished": "in_progress", "paused": "on_hold",
        "stopped": "on_hold",
    }.get(current_status, "not_started")


def next_process_status(process_type: str):
    return {
        "internal": "not_started", "outsource": "outsource_waiting",
        "inspection": "inspection_waiting", "packing": "packing_waiting",
        "shipping": "shipping_waiting",
    }.get(process_type, "not_started")


def product_progress_rows(search: dict[str, str] | None = None):
    search = search or {}
    filters = ["p.is_active = 1"]
    params = []
    status_filter = search.get("status_filter") or "active_hold"
    selected_statuses = PRODUCT_STATUS_FILTERS.get(status_filter, PRODUCT_STATUS_FILTERS["active_hold"])
    if selected_statuses:
        placeholders = ",".join("?" for _ in selected_statuses)
        filters.append(f"p.status IN ({placeholders})")
        params.extend(selected_statuses)
    if search.get("product_no"):
        filters.append("p.product_no LIKE ?")
        params.append(f"%{search['product_no']}%")
    if search.get("customer"):
        filters.append("p.customer LIKE ?")
        params.append(f"%{search['customer']}%")
    if search.get("name"):
        filters.append("p.name LIKE ?")
        params.append(f"%{search['name']}%")
    if search.get("due_date"):
        filters.append("p.due_date = ?")
        params.append(search["due_date"])
    if search.get("start_date"):
        filters.append("date(p.created_at) >= date(?)")
        params.append(search["start_date"])
    if search.get("end_date"):
        filters.append("date(p.created_at) <= date(?)")
        params.append(search["end_date"])

    product_rows = rows(
        f"""
        SELECT p.*,
               COUNT(pr.id) AS total_processes,
               SUM(CASE WHEN pr.progress_status = 'completed' THEN 1 ELSE 0 END) AS completed_processes,
               MIN(CASE
                   WHEN pr.progress_status IN ('in_progress', 'on_hold') THEN pr.process_no
                   WHEN pr.progress_status = 'not_started' THEN pr.process_no
                   ELSE NULL
               END) AS current_process_no
        FROM products p
        LEFT JOIN processes pr ON pr.product_id = p.id
        WHERE {" AND ".join(filters)}
        GROUP BY p.id
        ORDER BY COALESCE(p.due_date, '9999-12-31'), p.product_no
        """,
        params,
    )
    result = []
    for product in product_rows:
        total = product["total_processes"] or 0
        completed = product["completed_processes"] or 0
        progress_rate = round((completed / total) * 100) if total else 0
        current = rows(
        f"""
            SELECT name, progress_status
            FROM processes
            WHERE product_id = ?
            ORDER BY
                CASE progress_status
                    WHEN 'in_progress' THEN 1
                    WHEN 'on_hold' THEN 2
                    WHEN 'not_started' THEN 3
                    WHEN 'completed' THEN 4
                    ELSE 5
                END,
                process_no,
                id
            LIMIT 1
            """,
            (product["id"],),
        )
        if total and completed == total:
            status = "completed"
            current_process = "完了"
        elif current:
            status = current[0]["progress_status"]
            current_process = current[0]["name"]
        else:
            status = "not_started"
            current_process = "-"
        counts_conn = get_db()
        try:
            related_counts = product_delete_related_counts(counts_conn, product["id"])
        finally:
            counts_conn.close()
        product_block_reason = product_delete_block_reason(related_counts)
        result.append(
            {
                **dict(product),
                "total_processes": total,
                "completed_processes": completed,
                "current_process": current_process,
                "progress_rate": progress_rate,
                "process_status": status,
                "process_status_label": process_status_label(status),
                "process_status_class": process_status_class(status),
                "status_label": product["status"] or "進行中",
                "status_class": product_status_class(product["status"]),
                "related_counts": related_counts,
                "can_delete_normally": not bool(product_block_reason),
                "can_cancel_product": bool(product_block_reason) and product["status"] != "キャンセル",
            }
        )
    return result


def product_detail_data(product_id: int):
    product_rows = rows("SELECT * FROM products WHERE id = ?", (product_id,))
    if not product_rows:
        raise HTTPException(status_code=404, detail="Product not found")
    product_counts_conn = get_db()
    try:
        product_related_counts = product_delete_related_counts(product_counts_conn, product_id)
    finally:
        product_counts_conn.close()
    product_block_reason = product_delete_block_reason(product_related_counts)
    process_rows = rows(
        """
        SELECT pr.*,
               pm.display_order AS master_display_order,
               m.code AS machine_code, m.name AS machine_name,
               SUM(CASE WHEN r.status = 'stopped' THEN COALESCE(r.duration_minutes, 0) ELSE 0 END) AS actual_minutes,
               MIN(r.start_at) AS first_start_at,
               MAX(r.end_at) AS last_completed_at,
               EXISTS(SELECT 1 FROM machine_schedules ms WHERE ms.process_id = pr.id) AS has_schedule,
               (
                   EXISTS(SELECT 1 FROM operation_records ar WHERE ar.process_id = pr.id)
                   OR EXISTS(SELECT 1 FROM operation_events ae WHERE ae.process_id = pr.id)
               ) AS has_actual,
               latest_o.name AS latest_operator_name,
               latest_m.code AS latest_machine_code,
               latest_m.name AS latest_machine_name,
               (
                   SELECT ms.planned_start_at
                   FROM machine_schedules ms
                   WHERE ms.process_id = pr.id
                   ORDER BY datetime(ms.planned_start_at), ms.id
                   LIMIT 1
               ) AS first_schedule_start_at,
               (
                   SELECT ms.machine_id
                   FROM machine_schedules ms
                   WHERE ms.process_id = pr.id
                   ORDER BY datetime(ms.planned_start_at), ms.id
                   LIMIT 1
               ) AS first_schedule_machine_id,
               (
                   SELECT sm.code
                   FROM machine_schedules ms
                   JOIN machines sm ON sm.id = ms.machine_id
                   WHERE ms.process_id = pr.id
                   ORDER BY datetime(ms.planned_start_at), ms.id
                   LIMIT 1
               ) AS first_schedule_machine_code
        FROM processes pr
        LEFT JOIN process_masters pm ON pm.id = pr.process_master_id
        LEFT JOIN machines m ON m.id = pr.default_machine_id
        LEFT JOIN operation_records r ON r.process_id = pr.id
        LEFT JOIN operation_records latest_r ON latest_r.id = (
            SELECT id FROM operation_records
            WHERE process_id = pr.id
            ORDER BY datetime(start_at) DESC, id DESC
            LIMIT 1
        )
        LEFT JOIN operators latest_o ON latest_o.id = latest_r.operator_id
        LEFT JOIN machines latest_m ON latest_m.id = latest_r.machine_id
        WHERE pr.product_id = ?
        GROUP BY pr.id, pm.display_order, m.code, m.name,
                 latest_o.name, latest_m.code, latest_m.name
        ORDER BY COALESCE(pm.display_order, pr.process_no), pr.process_no, pr.id
        """,
        (product_id,),
    )
    all_process_rows = rows(
        """
        SELECT pr.id, pr.product_id, pr.process_no, pr.name, pr.process_master_id,
               pm.name AS master_name, pm.display_order AS master_display_order
        FROM processes pr
        LEFT JOIN process_masters pm ON pm.id = pr.process_master_id
        WHERE pr.product_id = ?
        ORDER BY COALESCE(pm.display_order, pr.process_no), pr.process_no, pr.id
        """,
        (product_id,),
    )
    displayed_ids = {row["id"] for row in process_rows}
    excluded = [dict(row) for row in all_process_rows if row["id"] not in displayed_ids]
    startup_logger.info(
        "product detail processes product_id=%s displayed=%s db_all=%s excluded=%s",
        product_id,
        [dict(row) for row in process_rows],
        [dict(row) for row in all_process_rows],
        excluded,
    )
    total = len(process_rows)
    completed = sum(1 for process in process_rows if process["progress_status"] == "completed")
    progress_rate = round((completed / total) * 100) if total else 0
    next_process = next((process for process in process_rows if process["progress_status"] != "completed"), None)
    next_process_name = next_process["name"] if next_process else ("完了" if total else "未登録")
    processes = []
    for process in process_rows:
        if process["has_actual"]:
            progress_stage = "進行中"
            progress_stage_class = "in-progress"
        elif process["has_schedule"]:
            progress_stage = "進行前"
            progress_stage_class = "on-hold"
        else:
            progress_stage = "新規"
            progress_stage_class = "not-started"
        target_date = (
            str(process["first_schedule_start_at"])[:10]
            if process["first_schedule_start_at"]
            else product_rows[0]["due_date"] or date.today().isoformat()
        )
        gantt_params = {
            "view": "week",
            "target_date": target_date,
            "product_id": process["product_id"],
            "process_id": process["id"],
        }
        if process["first_schedule_machine_id"]:
            gantt_params["machine_id"] = process["first_schedule_machine_id"]
        linked_machine_code = ""
        if not process["first_schedule_machine_code"]:
            linked_machines = process_machine_rows(process["id"])
            linked_machine_code = linked_machines[0]["machine_code"] if linked_machines else ""
        machine_group = (process["first_schedule_machine_code"] or linked_machine_code or "")[:1].upper()
        if machine_group in MACHINE_GROUPS:
            gantt_params["machine_group"] = machine_group
        status_label = process_status_label(process["progress_status"])
        status_class = process_status_class(process["progress_status"])
        counts_summary = {
            "has_schedule": bool(process["has_schedule"]),
            "has_actual": bool(process["has_actual"]),
        }
        count_conn = get_db()
        try:
            related_counts = process_related_counts(count_conn, process["id"], product_id)
        finally:
            count_conn.close()
        can_delete_normally = not process_delete_block_reason(related_counts)
        processes.append(
            {
                **dict(process),
                "status_label": status_label,
                "status_class": status_class,
                "progress_stage_label": progress_stage,
                "progress_stage_class": progress_stage_class,
                "can_delete_normally": can_delete_normally,
                "counts_summary": counts_summary,
                "related_counts": related_counts,
                "actual_minutes": process["actual_minutes"] or 0,
                "display_machine": (
                    f"{process['latest_machine_code']} {process['latest_machine_name']}"
                    if process["latest_machine_code"]
                    else (
                        f"{process['machine_code']} {process['machine_name']}"
                        if process["machine_code"]
                        else "-"
                    )
                ),
                "display_operator": process["latest_operator_name"] or "-",
                "display_started_at": process["started_at"] or process["first_start_at"] or "-",
                "display_completed_at": process["completed_at"] or process["last_completed_at"] or "-",
                "gantt_url": f"/schedules?{urlencode(gantt_params)}",
            }
        )
    return {
        "product": product_rows[0],
        "product_status_label": product_rows[0]["status"] or "進行中",
        "product_status_class": product_status_class(product_rows[0]["status"]),
        "product_related_counts": product_related_counts,
        "can_delete_product_normally": not bool(product_block_reason),
        "can_cancel_product": bool(product_block_reason) and product_rows[0]["status"] != "キャンセル",
        "processes": processes,
        "progress_rate": progress_rate,
        "completed_processes": completed,
        "total_processes": total,
        "next_process_name": next_process_name,
    }


def parse_date(value: str | None) -> date:
    if not value:
        return date.today()
    try:
        return date.fromisoformat(value)
    except ValueError:
        return date.today()


def current_month_dates():
    today = date.today()
    start_day = today.replace(day=1)
    end_day = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    return start_day, end_day


def summary_period_dates(start_date: str | None, end_date: str | None):
    default_start, default_end = current_month_dates()
    start_day = parse_date(start_date) if start_date else default_start
    end_day = parse_date(end_date) if end_date else default_end
    if end_day < start_day:
        start_day, end_day = end_day, start_day
    return start_day, end_day


def period_range(period: str, base_date: date):
    if period == "weekly":
        start_day = base_date - timedelta(days=base_date.weekday())
        end_day = start_day + timedelta(days=6)
    elif period == "monthly":
        start_day = base_date.replace(day=1)
        last_day = calendar.monthrange(base_date.year, base_date.month)[1]
        end_day = base_date.replace(day=last_day)
    else:
        period = "daily"
        start_day = base_date
        end_day = base_date
    start_at = datetime.combine(start_day, time.min)
    end_at = datetime.combine(end_day + timedelta(days=1), time.min)
    return period, start_day, end_day, start_at, end_at


def overlap_minutes(start_text: str, end_text: str | None, range_start: datetime, range_end: datetime):
    try:
        start_at = datetime.fromisoformat(start_text)
        end_at = datetime.fromisoformat(end_text) if end_text else datetime.now()
    except (TypeError, ValueError):
        return 0
    overlap_start = max(start_at, range_start)
    overlap_end = min(end_at, range_end)
    if overlap_end <= overlap_start:
        return 0
    return math.ceil((overlap_end - overlap_start).total_seconds() / 60)


def parse_datetime_local(value: str):
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid datetime") from exc


def normalized_start_hour(start_hour: int | str | None):
    try:
        hour = int(start_hour)
    except (TypeError, ValueError):
        return 8
    return max(0, min(hour, 23))


def schedule_period_range(view: str, base_date: date, start_hour: int | str | None = 8):
    start_hour = normalized_start_hour(start_hour)
    if view == "month":
        normalized, start_day, end_day, start_at, end_at = period_range("monthly", base_date)
        view = "month"
    elif view == "day":
        normalized, start_day, end_day, start_at, end_at = period_range("daily", base_date)
        view = "day"
    elif view in ("6h", "12h"):
        hours = 6 if view == "6h" else 12
        start_at = datetime.combine(base_date, time(start_hour, 0))
        end_at = start_at + timedelta(hours=hours)
        start_day = start_at.date()
        end_day = (end_at - timedelta(seconds=1)).date()
    else:
        normalized, start_day, end_day, start_at, end_at = period_range("weekly", base_date)
        view = "week"
    days = [start_day + timedelta(days=index) for index in range((end_day - start_day).days + 1)]
    return view, start_day, end_day, start_at, end_at, days


def datetime_local_value(value: str | None):
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value).strftime("%Y-%m-%dT%H:%M")
    except ValueError:
        return value.replace(" ", "T")[:16]


def snap_to_30_minutes(value: datetime):
    minute = 30 if value.minute >= 15 and value.minute < 45 else 0
    snapped = value.replace(minute=minute, second=0, microsecond=0)
    if value.minute >= 45:
        snapped += timedelta(hours=1)
    return snapped


def schedule_time_slots():
    slots = []
    current = datetime.combine(date.today(), time(8, 0))
    end = datetime.combine(date.today(), time(18, 0))
    while current <= end:
        slots.append(current.strftime("%H:%M"))
        current += timedelta(minutes=30)
    return slots


def gantt_datetime(value: str | None):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def gantt_display_datetime(value: datetime | str | None):
    if isinstance(value, str):
        value = gantt_datetime(value)
    if not value:
        return "-"
    return value.strftime("%Y/%m/%d %H:%M")


def gantt_left_width(start_at: datetime | None, end_at: datetime | None, timeline_start: datetime, timeline_end: datetime):
    if not start_at or not end_at or end_at <= timeline_start or start_at >= timeline_end:
        return None
    total_seconds = max((timeline_end - timeline_start).total_seconds(), 1)
    clipped_start = max(start_at, timeline_start)
    clipped_end = min(end_at, timeline_end)
    left_pct = ((clipped_start - timeline_start).total_seconds() / total_seconds) * 100
    width_pct = ((clipped_end - clipped_start).total_seconds() / total_seconds) * 100
    return {
        "left_pct": round(max(0, min(left_pct, 100)), 4),
        "width_pct": round(max(width_pct, 0.35), 4),
        "is_clipped_start": start_at < timeline_start,
        "is_clipped_end": end_at > timeline_end,
    }


def timeline_percent(value: datetime, timeline_start: datetime, timeline_end: datetime):
    total_seconds = max((timeline_end - timeline_start).total_seconds(), 1)
    return round(((value - timeline_start).total_seconds() / total_seconds) * 100, 4)


def build_gantt_timeline(view: str, start_at: datetime, end_at: datetime, days: list[date]):
    day_headers = []
    time_ticks = []
    grid_lines = []
    for day in days:
        day_start = datetime.combine(day, time.min)
        day_end = day_start + timedelta(days=1)
        left = timeline_percent(day_start, start_at, end_at)
        width = timeline_percent(min(day_end, end_at), start_at, end_at) - left
        if view == "month":
            label = day.strftime("%m/%d")
        else:
            label = f"{day.strftime('%m/%d')}（{['月','火','水','木','金','土','日'][day.weekday()]}）"
        day_headers.append({"left": left, "width": round(width, 4), "label": label, "is_today": day == date.today()})

    if view in ("6h", "12h"):
        total_hours = int((end_at - start_at).total_seconds() // 3600)
        step_minutes = 30 if view == "6h" else 60
        current = start_at
        while current <= end_at:
            left = timeline_percent(current, start_at, end_at)
            is_major = current.minute == 0 and (view == "6h" or current.hour % 2 == 0)
            label = current.strftime("%H:%M") if is_major else current.strftime("%M")
            time_ticks.append({"left": left, "label": label, "major": is_major})
            grid_lines.append({"left": left, "major": is_major})
            current += timedelta(minutes=step_minutes)
        if not grid_lines or grid_lines[-1]["left"] < 100:
            grid_lines.append({"left": 100, "major": True})
    elif view == "day":
        for hour in range(0, 25):
            tick_at = start_at + timedelta(hours=hour)
            left = timeline_percent(tick_at, start_at, end_at)
            label = f"{hour:02d}:00" if hour in (0, 4, 8, 12, 16, 20, 24) else f"{hour:02d}"
            time_ticks.append({"left": left, "label": label, "major": hour % 4 == 0})
            grid_lines.append({"left": left, "major": hour % 4 == 0})
    elif view == "week":
        for day in days:
            for hour in (0, 4, 8, 12, 16, 20):
                tick_at = datetime.combine(day, time(hour, 0))
                left = timeline_percent(tick_at, start_at, end_at)
                time_ticks.append({"left": left, "label": f"{hour:02d}", "major": hour == 0})
                grid_lines.append({"left": left, "major": hour == 0})
        grid_lines.append({"left": 100, "major": True})
    else:
        for day in days:
            tick_at = datetime.combine(day, time.min)
            left = timeline_percent(tick_at, start_at, end_at)
            label = day.strftime("%d")
            time_ticks.append({"left": left, "label": label, "major": day.day == 1 or day.weekday() == 0})
            grid_lines.append({"left": left, "major": day.day == 1 or day.weekday() == 0})
        grid_lines.append({"left": 100, "major": True})

    now = datetime.now()
    now_left = timeline_percent(now, start_at, end_at) if start_at <= now <= end_at else None
    min_width = {
        "6h": 980,
        "12h": 1180,
        "day": 1320,
        "week": 1840,
        "month": max(1840, len(days) * 72),
    }.get(view, 1840)
    return {
        "start": start_at.isoformat(),
        "end": end_at.isoformat(),
        "range_label": f"{gantt_display_datetime(start_at)} 〜 {gantt_display_datetime(end_at)}",
        "day_headers": day_headers,
        "time_ticks": time_ticks,
        "grid_lines": grid_lines,
        "now_left": now_left,
        "now_label": now.strftime("%m/%d %H:%M"),
        "min_width": min_width,
    }


def schedule_snapshot(row):
    return {
        "machine_id": row["machine_id"],
        "operator_id": row["operator_id"],
        "planned_start_at": row["planned_start_at"],
        "planned_end_at": row["planned_end_at"],
        "note": row["note"],
        "status": row["status"],
    }


def log_schedule_change(conn, schedule_id: int, before: dict, after: dict, changed_by: str = "local_user"):
    conn.execute(
        """
        INSERT INTO schedule_change_logs(schedule_id, changed_by, before_json, after_json)
        VALUES (?, ?, ?, ?)
        """,
        (
            schedule_id,
            changed_by,
            json.dumps(before, ensure_ascii=False, sort_keys=True),
            json.dumps(after, ensure_ascii=False, sort_keys=True),
        ),
    )


def linked_process_ids_text(value) -> str:
    return ",".join(str(part).strip() for part in str(value or "").split(",") if str(part).strip())


def process_master_id_for_process(conn, process_id: int):
    process = conn.execute("SELECT process_master_id FROM processes WHERE id = ?", (process_id,)).fetchone()
    if not process:
        return None
    return process["process_master_id"]


def active_operator_link_count(conn, process_master_id: int | None):
    if not process_master_id:
        return 0
    return conn.execute(
        "SELECT COUNT(*) AS count FROM process_operator_links WHERE process_master_id = ? AND is_active = 1",
        (process_master_id,),
    ).fetchone()["count"]


def active_operator_candidates(include_inactive_current_user_id: int | None = None):
    extra = ""
    params = []
    if include_inactive_current_user_id:
        extra = " OR u.id = ?"
        params.append(include_inactive_current_user_id)
    candidates = rows(
        f"""
        SELECT u.*, o.id AS candidate_operator_id, o.code AS operator_code, o.name AS operator_name,
               COALESCE(linked.linked_process_master_ids, '') AS linked_process_master_ids
        FROM users u
        LEFT JOIN operators o ON o.id = u.operator_id
        LEFT JOIN (
            SELECT user_id, GROUP_CONCAT(process_master_id) AS linked_process_master_ids
            FROM process_operator_links
            WHERE is_active = 1
            GROUP BY user_id
        ) linked ON linked.user_id = u.id
        WHERE (
            u.is_active = 1
            AND COALESCE(u.is_operator, 0) = 1
            AND u.operator_id IS NOT NULL
        ){extra}
        ORDER BY COALESCE(o.code, ''), COALESCE(u.display_name, u.username), u.id
        """,
        tuple(params),
    )
    result = []
    for row in candidates:
        item = dict(row)
        item["linked_process_master_ids"] = linked_process_ids_text(item.get("linked_process_master_ids"))
        result.append(item)
    return result


def schedule_operator_candidates(include_operator_id: int | None = None):
    candidate_rows = active_operator_candidates()
    result = [
        {
            "id": item["candidate_operator_id"] or item["operator_id"],
            "user_id": item["id"],
            "code": item.get("operator_code") or "",
            "name": item.get("operator_name") or item.get("display_name") or item.get("username") or "",
            "linked_process_master_ids": item.get("linked_process_master_ids") or "",
            "is_current_only": 0,
        }
        for item in candidate_rows
        if item.get("candidate_operator_id") or item.get("operator_id")
    ]
    if include_operator_id and not any(str(item["id"]) == str(include_operator_id) for item in result):
        current = rows(
            """
            SELECT o.id, o.code, o.name, u.id AS user_id,
                   COALESCE(linked.linked_process_master_ids, '') AS linked_process_master_ids
            FROM operators o
            LEFT JOIN users u ON u.operator_id = o.id
            LEFT JOIN (
                SELECT user_id, GROUP_CONCAT(process_master_id) AS linked_process_master_ids
                FROM process_operator_links
                WHERE is_active = 1
                GROUP BY user_id
            ) linked ON linked.user_id = u.id
            WHERE o.id = ?
            """,
            (include_operator_id,),
        )
        if current:
            item = dict(current[0])
            item["linked_process_master_ids"] = linked_process_ids_text(item.get("linked_process_master_ids"))
            item["is_current_only"] = 1
            result.append(item)
    return result


def work_user_allowed_for_process(conn, user_id: int, process_id: int):
    user = conn.execute(
        """
        SELECT *
        FROM users
        WHERE id = ?
          AND is_active = 1
          AND COALESCE(is_operator, 0) = 1
          AND operator_id IS NOT NULL
        """,
        (user_id,),
    ).fetchone()
    if not user:
        return None
    process_master_id = process_master_id_for_process(conn, process_id)
    if not process_master_id or active_operator_link_count(conn, process_master_id) == 0:
        return user
    linked = conn.execute(
        """
        SELECT id
        FROM process_operator_links
        WHERE process_master_id = ?
          AND user_id = ?
          AND is_active = 1
        """,
        (process_master_id, user_id),
    ).fetchone()
    return user if linked else None


def schedule_operator_allowed_for_process(operator_id: str | int | None, process_id: int):
    if not operator_id:
        return True
    conn = get_db()
    try:
        user = conn.execute(
            """
            SELECT *
            FROM users
            WHERE operator_id = ?
              AND is_active = 1
              AND COALESCE(is_operator, 0) = 1
            ORDER BY id
            LIMIT 1
            """,
            (int(operator_id),),
        ).fetchone()
        if not user:
            return False
        return bool(work_user_allowed_for_process(conn, user["id"], process_id))
    finally:
        conn.close()


def schedule_options():
    return {
        "products": rows("SELECT * FROM products WHERE is_active = 1 AND status = '進行中' ORDER BY customer, product_no, name, id"),
        "processes": rows(
            """
            SELECT pr.*, p.customer, p.product_no, p.name AS product_name,
                   pr.current_status AS status
            FROM processes pr
            JOIN products p ON p.id = pr.product_id
            LEFT JOIN process_masters pm ON pm.id = pr.process_master_id
            WHERE COALESCE(pm.is_active, 1) = 1
              AND p.is_active = 1
              AND p.status = '進行中'
            ORDER BY p.customer, p.product_no, p.name, COALESCE(pr.process_no, pm.display_order), pr.process_no, pr.id
            """
        ),
        "machines": rows("SELECT * FROM machines WHERE is_active = 1 ORDER BY display_order, code"),
        "operators": schedule_operator_candidates(),
    }


def process_machine_rows(process_id: int, include_machine_id: int | None = None):
    process = rows(
        """
        SELECT pr.id, pr.process_master_id, pr.name
        FROM processes pr
        WHERE pr.id = ?
        """,
        (process_id,),
    )
    if not process or not process[0]["process_master_id"]:
        return []
    params = [process[0]["process_master_id"]]
    include_sql = ""
    if include_machine_id:
        include_sql = " OR m.id = ?"
        params.append(include_machine_id)
    return rows(
        f"""
        SELECT pml.id, pml.process_id AS process_master_id,
               m.id AS machine_id, m.code AS machine_code, m.name AS machine_name,
               pml.priority, pml.is_default, pml.is_active,
               CASE WHEN pml.id IS NULL THEN 0 ELSE 1 END AS is_linked
        FROM machines m
        LEFT JOIN process_machine_links pml
          ON pml.machine_id = m.id
         AND pml.process_id = ?
         AND pml.is_active = 1
        WHERE m.is_active = 1
          AND (pml.id IS NOT NULL{include_sql})
        ORDER BY COALESCE(pml.is_default, 0) DESC,
                 COALESCE(pml.priority, 9999),
                 m.display_order,
                 m.code
        """,
        tuple(params),
    )


def process_machine_link_rows(active_only: bool = False):
    where = "WHERE pml.is_active = 1" if active_only else ""
    return rows(
        f"""
        SELECT pml.*, pm.name AS process_name, pm.display_order AS process_order,
               m.code AS machine_code, m.name AS machine_name
        FROM process_machine_links pml
        JOIN process_masters pm ON pm.id = pml.process_id
        JOIN machines m ON m.id = pml.machine_id
        {where}
        ORDER BY pm.display_order, pm.name, pml.priority, m.display_order, m.code
        """
    )


def upsert_process_machine_link(process_id: int, machine_id: int, priority: int, is_default: int, is_active: int, note: str):
    process = rows("SELECT id FROM process_masters WHERE id = ?", (process_id,))
    machine = rows("SELECT id FROM machines WHERE id = ?", (machine_id,))
    if not process or not machine:
        return "missing"
    existing = rows(
        "SELECT id FROM process_machine_links WHERE process_id = ? AND machine_id = ?",
        (process_id, machine_id),
    )
    if existing:
        execute(
            """
            UPDATE process_machine_links
            SET priority = ?, is_default = ?, is_active = ?, note = ?, updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (priority, is_default, is_active, note, existing[0]["id"]),
        )
        return existing[0]["id"]
    execute(
        """
        INSERT INTO process_machine_links(process_id, machine_id, priority, is_default, is_active, note)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (process_id, machine_id, priority, is_default, is_active, note),
    )
    return "created"


def schedule_machine_error(process_id: int, machine_id: int, current_machine_id: int | None = None):
    machine = rows("SELECT id FROM machines WHERE id = ? AND is_active = 1", (machine_id,))
    if not machine:
        return "machine_mismatch"
    linked = process_machine_rows(process_id)
    if not linked:
        return "process_not_schedulable"
    if any(int(item["machine_id"]) == int(machine_id) for item in linked):
        return None
    if current_machine_id and int(current_machine_id) == int(machine_id):
        return None
    return "machine_mismatch"
    return None


def schedule_overlap_exists(machine_id: int, start_at: datetime, end_at: datetime, exclude_id: int | None = None):
    params = [
        machine_id,
        end_at.strftime("%Y-%m-%d %H:%M:%S"),
        start_at.strftime("%Y-%m-%d %H:%M:%S"),
    ]
    exclude_sql = ""
    if exclude_id:
        exclude_sql = "AND id <> ?"
        params.append(exclude_id)
    found = rows(
        f"""
        SELECT id
        FROM machine_schedules
        WHERE machine_id = ?
          AND datetime(planned_start_at) < datetime(?)
          AND datetime(planned_end_at) > datetime(?)
          {exclude_sql}
        LIMIT 1
        """,
        params,
    )
    return bool(found)


def actual_minutes_for_process(process_id: int):
    record = rows(
        """
        SELECT SUM(COALESCE(duration_minutes, 0)) AS actual_minutes
        FROM operation_records
        WHERE process_id = ? AND status = 'stopped'
        """,
        (process_id,),
    )[0]
    return record["actual_minutes"] or 0


def schedule_display_status(schedule, now: datetime):
    if schedule["product_status"] == "完了":
        return "completed"
    if schedule["product_status"] == "保留":
        return "on_hold"
    if schedule["product_status"] == "キャンセル":
        return "not_started"
    status = schedule["schedule_status"]
    if status != "completed" and schedule["planned_end_at"]:
        try:
            if datetime.fromisoformat(schedule["planned_end_at"]) < now:
                return "delayed"
        except ValueError:
            pass
    return status


def schedule_nav(view: str, base_date: date, start_hour: int):
    hours = 6 if view == "6h" else 12 if view == "12h" else None
    if hours:
        current = datetime.combine(base_date, time(start_hour, 0))
        previous_at = current - timedelta(hours=hours)
        next_at = current + timedelta(hours=hours)
        return {
            "previous_date": previous_at.date().isoformat(),
            "previous_hour": previous_at.hour,
            "next_date": next_at.date().isoformat(),
            "next_hour": next_at.hour,
            "today_date": date.today().isoformat(),
            "today_hour": normalized_start_hour(datetime.now().hour),
        }
    delta = timedelta(days=1 if view == "day" else 7 if view == "week" else 31)
    return {
        "previous_date": (base_date - delta).isoformat(),
        "previous_hour": start_hour,
        "next_date": (base_date + delta).isoformat(),
        "next_hour": start_hour,
        "today_date": date.today().isoformat(),
        "today_hour": start_hour,
    }


def gantt_view_links(base_path: str, current_view: str, base_date: date, start_hour: int, machine_group: str | None = None, search: dict[str, str] | None = None):
    links = []
    for value, label in (("6h", "6時間"), ("12h", "12時間"), ("day", "日"), ("week", "週"), ("month", "月")):
        params = {
            "view": value,
            "target_date": base_date.isoformat(),
            "start_hour": start_hour,
        }
        if machine_group is not None:
            params["machine_group"] = machine_group
        if search:
            params.update({key: val for key, val in search.items() if val})
        links.append({"value": value, "label": label, "url": f"{base_path}?{urlencode(params)}", "active": value == current_view})
    return links


def machine_schedule_data(
    view: str,
    base_date: date,
    machine_group: str = "all",
    start_hour: int | str | None = 8,
    highlight_product_id: int | str | None = None,
    highlight_process_id: int | str | None = None,
):
    start_hour = normalized_start_hour(start_hour)
    view, start_day, end_day, start_at, end_at, days = schedule_period_range(view, base_date, start_hour)
    selected_group = machine_group if machine_group in MACHINE_GROUPS else "all"
    group_prefix = MACHINE_GROUPS[selected_group]["prefix"]
    machine_filters = ["is_active = 1"]
    machine_params = []
    if group_prefix:
        machine_filters.append("UPPER(code) LIKE ?")
        machine_params.append(f"{group_prefix}%")
    machines = rows(
        f"SELECT * FROM machines WHERE {' AND '.join(machine_filters)} ORDER BY display_order, code",
        tuple(machine_params),
    )
    machine_ids = [machine["id"] for machine in machines]
    schedule_filters = [
        "datetime(s.planned_start_at) < datetime(?)",
        "datetime(s.planned_end_at) >= datetime(?)",
    ]
    schedule_params = [end_at.strftime("%Y-%m-%d %H:%M:%S"), start_at.strftime("%Y-%m-%d %H:%M:%S")]
    if machine_ids:
        schedule_filters.append(f"s.machine_id IN ({','.join(['?'] * len(machine_ids))})")
        schedule_params.extend(machine_ids)
    else:
        schedule_filters.append("1 = 0")
    schedule_rows = rows(
        f"""
        SELECT s.*, s.status AS schedule_status,
               m.code AS machine_code, m.name AS machine_name,
               p.product_no, p.name AS product_name, p.status AS product_status,
               pr.name AS process_name, pr.process_no, pr.planned_minutes,
               o.name AS operator_name
        FROM machine_schedules s
        JOIN machines m ON m.id = s.machine_id
        JOIN products p ON p.id = s.product_id
        JOIN processes pr ON pr.id = s.process_id
        LEFT JOIN operators o ON o.id = s.operator_id
        WHERE {' AND '.join(schedule_filters)}
        ORDER BY datetime(s.planned_start_at), s.id
        """,
        tuple(schedule_params),
    )
    now = datetime.now()
    schedules_by_machine_day = {
        machine["id"]: {day.isoformat(): [] for day in days}
        for machine in machines
    }
    timeline = build_gantt_timeline(view, start_at, end_at, days)
    list_rows = []
    for schedule in schedule_rows:
        display_status = schedule_display_status(schedule, now)
        actual_minutes = actual_minutes_for_process(schedule["process_id"])
        planned_duration = overlap_minutes(schedule["planned_start_at"], schedule["planned_end_at"], datetime.min, datetime.max)
        variance = actual_minutes - planned_duration if actual_minutes else None
        planned_start_dt = gantt_datetime(schedule["planned_start_at"])
        planned_end_dt = gantt_datetime(schedule["planned_end_at"])
        position = gantt_left_width(planned_start_dt, planned_end_dt, start_at, end_at) or {"left_pct": 0, "width_pct": 0}
        planned_start_display = gantt_display_datetime(planned_start_dt)
        planned_end_display = gantt_display_datetime(planned_end_dt)
        machine_label = f"{schedule['machine_code']} {schedule['machine_name']}"
        process_label = f"{schedule['process_no']} {schedule['process_name']}"
        tooltip = "\n".join(
            [
                f"工番: {schedule['product_no']}",
                f"品名: {schedule['product_name']}",
                f"工程: {process_label}",
                f"機械: {machine_label}",
                f"開始予定: {planned_start_display}",
                f"終了予定: {planned_end_display}",
            ]
        )
        item = {
            **dict(schedule),
            "display_status": display_status,
            "status_label": process_status_label(display_status),
            "status_class": process_status_class(display_status),
            "actual_minutes": actual_minutes,
            "planned_duration": planned_duration,
            "variance_minutes": format_signed_minutes(variance),
            "left_pct": position["left_pct"],
            "width_pct": position["width_pct"],
            "planned_start_display": planned_start_display,
            "planned_end_display": planned_end_display,
            "time_range_label": f"{planned_start_dt.strftime('%H:%M') if planned_start_dt else '-'}-{planned_end_dt.strftime('%H:%M') if planned_end_dt else '-'}",
            "machine_label": machine_label,
            "process_label": process_label,
            "tooltip": tooltip,
            "product_url": f"/products/{schedule['product_id']}#process-{schedule['process_id']}",
            "is_highlight": (
                str(schedule["product_id"]) == str(highlight_product_id)
                and str(schedule["process_id"]) == str(highlight_process_id)
            ),
        }
        list_rows.append(item)
        scheduled_day = datetime.fromisoformat(schedule["planned_start_at"]).date().isoformat()
        if schedule["machine_id"] in schedules_by_machine_day and scheduled_day in schedules_by_machine_day[schedule["machine_id"]]:
            schedules_by_machine_day[schedule["machine_id"]][scheduled_day].append(item)
    lanes = []
    for machine in machines:
        lane_items = [item for item in list_rows if item["machine_id"] == machine["id"] and item["width_pct"] > 0]
        lanes.append({"machine": machine, "schedule_items": lane_items})
    return {
        **schedule_options(),
        "view": view,
        "base_date": base_date.isoformat(),
        "start_hour": start_hour,
        "nav": schedule_nav(view, base_date, start_hour),
        "view_links": gantt_view_links("/schedules", view, base_date, start_hour, selected_group),
        "start_day": start_day,
        "end_day": end_day,
        "period_label": timeline["range_label"],
        "days": days,
        "machines": machines,
        "machine_group": selected_group,
        "machine_groups": MACHINE_GROUPS,
        "grid": schedules_by_machine_day,
        "rows": list_rows,
        "time_slots": schedule_time_slots(),
        "timeline": timeline,
        "lanes": lanes,
    }


def job_gantt_data(view: str, base_date: date, search: dict[str, str] | None = None):
    search = search or {}
    view, start_day, end_day, start_at, end_at, days = schedule_period_range(view, base_date)
    filters = [
        "datetime(s.planned_start_at) < datetime(?)",
        "datetime(s.planned_end_at) >= datetime(?)",
    ]
    params = [end_at.strftime("%Y-%m-%d %H:%M:%S"), start_at.strftime("%Y-%m-%d %H:%M:%S")]
    if not search.get("status"):
        filters.append("p.status IN ('進行中', '保留')")
    if search.get("customer"):
        filters.append("p.customer LIKE ?")
        params.append(f"%{search['customer']}%")
    if search.get("product_no"):
        filters.append("p.product_no LIKE ?")
        params.append(f"%{search['product_no']}%")
    if search.get("product_name"):
        filters.append("p.name LIKE ?")
        params.append(f"%{search['product_name']}%")
    if search.get("process_name"):
        filters.append("pr.name LIKE ?")
        params.append(f"%{search['process_name']}%")
    if search.get("machine_id"):
        filters.append("s.machine_id = ?")
        params.append(search["machine_id"])
    if search.get("due_date"):
        filters.append("p.due_date = ?")
        params.append(search["due_date"])

    schedule_rows = rows(
        f"""
        SELECT s.*, s.status AS schedule_status,
               p.product_no, p.name AS product_name, p.customer,
               p.due_date, p.status AS product_status,
               pr.name AS process_name, pr.process_no, pr.planned_minutes,
               m.code AS machine_code, m.name AS machine_name,
               o.name AS operator_name,
               actual.first_start_at, actual.last_end_at,
               COALESCE(actual.actual_minutes, 0) AS actual_minutes
        FROM machine_schedules s
        JOIN products p ON p.id = s.product_id
        JOIN processes pr ON pr.id = s.process_id
        JOIN machines m ON m.id = s.machine_id
        LEFT JOIN operators o ON o.id = s.operator_id
        LEFT JOIN (
            SELECT process_id,
                   MIN(start_at) AS first_start_at,
                   MAX(end_at) AS last_end_at,
                   SUM(CASE WHEN status = 'stopped' THEN COALESCE(duration_minutes, 0) ELSE 0 END) AS actual_minutes
            FROM operation_records
            GROUP BY process_id
        ) actual ON actual.process_id = pr.id
        WHERE {" AND ".join(filters)}
        ORDER BY p.product_no, datetime(s.planned_start_at), pr.process_no, s.id
        """,
        params,
    )

    now = datetime.now()
    products = {}
    grid = {}
    list_rows = []
    for schedule in schedule_rows:
        display_status = schedule_display_status(schedule, now)
        if search.get("status") and display_status != search["status"]:
            continue
        planned_duration = overlap_minutes(schedule["planned_start_at"], schedule["planned_end_at"], datetime.min, datetime.max)
        item = {
            **dict(schedule),
            "display_status": display_status,
            "status_label": process_status_label(display_status),
            "status_class": process_status_class(display_status),
            "planned_duration": planned_duration,
            "detail": {
                "customer": schedule["customer"],
                "product_no": schedule["product_no"],
                "product_name": schedule["product_name"],
                "process_name": f"{schedule['process_no']} {schedule['process_name']}",
                "machine": f"{schedule['machine_code']} {schedule['machine_name']}",
                "operator": schedule["operator_name"],
                "planned_start_at": schedule["planned_start_at"],
                "planned_end_at": schedule["planned_end_at"],
                "actual_start_at": schedule["first_start_at"],
                "actual_end_at": schedule["last_end_at"],
                "planned_minutes": f"{planned_duration}分",
                "actual_minutes": f"{schedule['actual_minutes'] or 0}分",
                "status": process_status_label(display_status),
                "note": schedule["note"],
            },
        }
        products[schedule["product_id"]] = {
            "id": schedule["product_id"],
            "product_no": schedule["product_no"],
            "customer": schedule["customer"],
            "name": schedule["product_name"],
            "due_date": schedule["due_date"],
            "status": schedule["product_status"],
        }
        grid.setdefault(schedule["product_id"], {day.isoformat(): [] for day in days})
        scheduled_day = datetime.fromisoformat(schedule["planned_start_at"]).date().isoformat()
        if scheduled_day in grid[schedule["product_id"]]:
            grid[schedule["product_id"]][scheduled_day].append(item)
        list_rows.append(item)

    product_rows = sorted(products.values(), key=lambda item: (item["product_no"], item["id"]))
    return {
        "view": view,
        "base_date": base_date.isoformat(),
        "start_day": start_day,
        "end_day": end_day,
        "days": days,
        "products": product_rows,
        "grid": grid,
        "rows": list_rows,
        "time_slots": schedule_time_slots(),
        "machines": rows("SELECT * FROM machines WHERE is_active = 1 ORDER BY display_order, code"),
        "status_options": [
            ("", "進行中・保留の工番"),
            ("not_started", "未着手"),
            ("in_progress", "進行中"),
            ("completed", "完了"),
            ("on_hold", "保留"),
            ("delayed", "遅延"),
        ],
        "search": search,
    }


def job_gantt_data_v2(view: str, base_date: date, search: dict[str, str] | None = None, start_hour: int | str | None = 8):
    search = search or {}
    start_hour = normalized_start_hour(start_hour)
    view, start_day, end_day, start_at, end_at, days = schedule_period_range(view, base_date, start_hour)
    filters = [
        "datetime(s.planned_start_at) < datetime(?)",
        "datetime(s.planned_end_at) >= datetime(?)",
    ]
    params = [end_at.strftime("%Y-%m-%d %H:%M:%S"), start_at.strftime("%Y-%m-%d %H:%M:%S")]
    if not search.get("status"):
        filters.append("p.status IN ('進行中', '保留')")
    if search.get("customer"):
        filters.append("p.customer LIKE ?")
        params.append(f"%{search['customer']}%")
    if search.get("product_no"):
        filters.append("p.product_no LIKE ?")
        params.append(f"%{search['product_no']}%")
    if search.get("product_name"):
        filters.append("p.name LIKE ?")
        params.append(f"%{search['product_name']}%")
    if search.get("process_name"):
        filters.append("pr.name LIKE ?")
        params.append(f"%{search['process_name']}%")
    if search.get("machine_id"):
        filters.append("s.machine_id = ?")
        params.append(search["machine_id"])
    if search.get("due_date"):
        filters.append("p.due_date = ?")
        params.append(search["due_date"])

    schedule_rows = rows(
        f"""
        SELECT s.*, s.status AS schedule_status,
               p.product_no, p.name AS product_name, p.customer,
               p.due_date, p.status AS product_status,
               pr.name AS process_name, pr.process_no, pr.planned_minutes,
               m.code AS machine_code, m.name AS machine_name,
               o.name AS operator_name,
               actual.first_start_at, actual.last_end_at,
               COALESCE(actual.actual_minutes, 0) AS actual_minutes
        FROM machine_schedules s
        JOIN products p ON p.id = s.product_id
        JOIN processes pr ON pr.id = s.process_id
        JOIN machines m ON m.id = s.machine_id
        LEFT JOIN operators o ON o.id = s.operator_id
        LEFT JOIN (
            SELECT process_id,
                   MIN(start_at) AS first_start_at,
                   MAX(end_at) AS last_end_at,
                   SUM(CASE WHEN status = 'stopped' THEN COALESCE(duration_minutes, 0) ELSE 0 END) AS actual_minutes
            FROM operation_records
            GROUP BY process_id
        ) actual ON actual.process_id = pr.id
        WHERE {" AND ".join(filters)}
        ORDER BY p.product_no, datetime(s.planned_start_at), pr.process_no, s.id
        """,
        params,
    )

    now = datetime.now()
    products = {}
    grid = {}
    list_rows = []
    flow_counters = {}
    timeline = build_gantt_timeline(view, start_at, end_at, days)
    for schedule in schedule_rows:
        display_status = schedule_display_status(schedule, now)
        if search.get("status") and display_status != search["status"]:
            continue

        start_dt = datetime.fromisoformat(schedule["planned_start_at"])
        end_dt = datetime.fromisoformat(schedule["planned_end_at"])
        position = gantt_left_width(start_dt, end_dt, start_at, end_at) or {"left_pct": 0, "width_pct": 0}
        planned_duration = overlap_minutes(schedule["planned_start_at"], schedule["planned_end_at"], datetime.min, datetime.max)
        planned_start_display = start_dt.strftime("%Y/%m/%d %H:%M")
        planned_end_display = end_dt.strftime("%Y/%m/%d %H:%M")
        time_range_label = f"{start_dt.strftime('%m/%d %H:%M')} - {end_dt.strftime('%m/%d %H:%M')}"
        machine_label = f"{schedule['machine_code']} {schedule['machine_name']}"
        process_label = f"{schedule['process_no']} {schedule['process_name']}"
        product_id = schedule["product_id"]
        flow_counters[product_id] = flow_counters.get(product_id, 0) + 1
        tooltip = "\n".join(
            [
                f"品名: {schedule['product_name']}",
                f"工番: {schedule['product_no']}",
                f"工程: {process_label}",
                f"機械: {machine_label}",
                f"開始予定: {planned_start_display}",
                f"終了予定: {planned_end_display}",
            ]
        )
        item = {
            **dict(schedule),
            "display_status": display_status,
            "status_label": process_status_label(display_status),
            "status_class": process_status_class(display_status),
            "planned_duration": planned_duration,
            "planned_start_display": planned_start_display,
            "planned_end_display": planned_end_display,
            "time_range_label": time_range_label,
            "machine_label": machine_label,
            "process_label": process_label,
            "tooltip": tooltip,
            "flow_index": flow_counters[product_id],
            "left_pct": position["left_pct"],
            "width_pct": position["width_pct"],
            "product_url": f"/products/{product_id}#process-{schedule['process_id']}",
            "detail": {
                "customer": schedule["customer"],
                "product_no": schedule["product_no"],
                "product_name": schedule["product_name"],
                "process_name": process_label,
                "machine": machine_label,
                "operator": schedule["operator_name"],
                "planned_start_at": planned_start_display,
                "planned_end_at": planned_end_display,
                "actual_start_at": schedule["first_start_at"],
                "actual_end_at": schedule["last_end_at"],
                "planned_minutes": f"{planned_duration}分",
                "actual_minutes": f"{schedule['actual_minutes'] or 0}分",
                "status": process_status_label(display_status),
                "note": schedule["note"],
            },
        }
        products[product_id] = {
            "id": product_id,
            "product_no": schedule["product_no"],
            "customer": schedule["customer"],
            "name": schedule["product_name"],
            "due_date": schedule["due_date"],
            "status": schedule["product_status"],
        }
        grid.setdefault(product_id, {day.isoformat(): [] for day in days})
        scheduled_day = start_dt.date().isoformat()
        if scheduled_day in grid[product_id]:
            grid[product_id][scheduled_day].append(item)
        list_rows.append(item)

    product_rows = sorted(products.values(), key=lambda item: (item["product_no"], item["id"]))
    lanes = []
    for product in product_rows:
        lane_items = [item for item in list_rows if item["product_id"] == product["id"] and item["width_pct"] > 0]
        lanes.append({"product": product, "schedule_items": lane_items})
    return {
        "view": view,
        "base_date": base_date.isoformat(),
        "start_hour": start_hour,
        "nav": schedule_nav(view, base_date, start_hour),
        "view_links": gantt_view_links("/gantt/jobs", view, base_date, start_hour, search=search),
        "start_day": start_day,
        "end_day": end_day,
        "period_label": timeline["range_label"],
        "days": days,
        "products": product_rows,
        "grid": grid,
        "rows": list_rows,
        "time_slots": schedule_time_slots(),
        "timeline": timeline,
        "lanes": lanes,
        "machines": rows("SELECT * FROM machines WHERE is_active = 1 ORDER BY display_order, code"),
        "status_options": [
            ("", "進行中・保留の工番"),
            ("not_started", "未着手"),
            ("in_progress", "進行中"),
            ("completed", "完了"),
            ("on_hold", "保留"),
            ("delayed", "遅延"),
        ],
        "search": search,
    }


def machine_utilization_report(period: str, base_date: date, planned_minutes_per_day: int):
    period, start_day, end_day, start_at, end_at = period_range(period, base_date)
    planned_minutes_per_day = max(0, planned_minutes_per_day)
    days = (end_day - start_day).days + 1
    planned_minutes = planned_minutes_per_day * days
    machine_rows = rows(
        """
        SELECT id, code, name
        FROM machines
        WHERE is_active = 1
        ORDER BY display_order, code
        """
    )
    record_rows = rows(
        """
        SELECT machine_id, start_at, end_at
        FROM operation_records
        WHERE datetime(start_at) < datetime(?)
          AND (end_at IS NULL OR datetime(end_at) > datetime(?))
        """,
        (end_at.strftime("%Y-%m-%d %H:%M:%S"), start_at.strftime("%Y-%m-%d %H:%M:%S")),
    )
    running_by_machine = {machine["id"]: 0 for machine in machine_rows}
    for record in record_rows:
        running_by_machine[record["machine_id"]] = running_by_machine.get(record["machine_id"], 0) + overlap_minutes(
            record["start_at"],
            record["end_at"],
            start_at,
            end_at,
        )

    report_rows = []
    for machine in machine_rows:
        run_minutes = running_by_machine.get(machine["id"], 0)
        stop_minutes = max(0, planned_minutes - run_minutes)
        utilization_rate = round((run_minutes / planned_minutes) * 100, 1) if planned_minutes else 0
        report_rows.append(
            {
                "machine_id": machine["id"],
                "machine_code": machine["code"],
                "machine_name": machine["name"],
                "run_minutes": run_minutes,
                "stop_minutes": stop_minutes,
                "planned_minutes": planned_minutes,
                "utilization_rate": utilization_rate,
                "utilization_bar": min(utilization_rate, 100),
            }
        )
    report_rows.sort(key=lambda item: (item["utilization_rate"], item["run_minutes"]), reverse=True)
    return {
        "period": period,
        "base_date": base_date.isoformat(),
        "start_day": start_day,
        "end_day": end_day,
        "planned_minutes_per_day": planned_minutes_per_day,
        "days": days,
        "rows": report_rows,
    }


def dashboard_data():
    machines = rows(
        """
        SELECT m.*,
               r.id AS record_id, r.start_at AS run_start_at, r.is_stopped AS run_is_stopped,
               r.stopped_at AS run_stopped_at, r.stop_reason_text AS run_stop_reason,
               r.planned_minutes AS run_planned_minutes, r.work_phase AS run_work_phase,
               rp.customer AS run_customer, rp.product_no AS run_product_no, rp.name AS run_product_name,
               rpr.name AS run_process_name, rpr.process_no AS run_process_no,
               rpr.current_status AS run_process_status,
               rpr.planned_minutes AS event_planned_minutes,
               ro.name AS run_operator_name,
               e.event_type, e.created_at AS event_created_at, e.note AS event_note,
               ep.customer AS event_customer, ep.product_no AS event_product_no, ep.name AS event_product_name,
               epr.name AS event_process_name, epr.process_no AS event_process_no,
               epr.planned_minutes AS event_process_planned_minutes,
               eo.name AS event_operator_name,
               last_r.stop_note AS last_stop_note,
               last_r.planned_minutes AS last_planned_minutes,
               last_r.duration_minutes AS last_duration_minutes,
               last_r.variance_minutes AS last_variance_minutes,
               last_r.achievement_rate AS last_achievement_rate,
               lp.customer AS last_customer, lp.product_no AS last_product_no, lp.name AS last_product_name,
               lpr.name AS last_process_name, lpr.process_no AS last_process_no,
               lo.name AS last_operator_name
        FROM machines m
        LEFT JOIN operation_records r
               ON r.machine_id = m.id AND r.status = 'running'
        LEFT JOIN products rp ON rp.id = r.product_id
        LEFT JOIN processes rpr ON rpr.id = r.process_id
        LEFT JOIN operators ro ON ro.id = r.operator_id
        LEFT JOIN operation_events e ON e.id = (
            SELECT id FROM operation_events
            WHERE machine_id = m.id
            ORDER BY datetime(created_at) DESC, id DESC
            LIMIT 1
        )
        LEFT JOIN products ep ON ep.id = e.product_id
        LEFT JOIN processes epr ON epr.id = e.process_id
        LEFT JOIN operators eo ON eo.id = e.operator_id
        LEFT JOIN operation_records last_r ON last_r.id = (
            SELECT id FROM operation_records
            WHERE machine_id = m.id AND status = 'stopped'
            ORDER BY datetime(end_at) DESC, id DESC
            LIMIT 1
        )
        LEFT JOIN products lp ON lp.id = last_r.product_id
        LEFT JOIN processes lpr ON lpr.id = last_r.process_id
        LEFT JOIN operators lo ON lo.id = last_r.operator_id
        WHERE m.is_active = 1
        ORDER BY m.display_order, m.code
        """
    )
    now = datetime.now()
    status_counts = {"稼働中": 0, "段取り中": 0, "中断中": 0, "異常停止": 0, "停止中": 0}
    status_classes = {
        "稼働中": "running",
        "段取り中": "setup",
        "中断中": "setup",
        "異常停止": "alarm",
        "停止中": "stopped",
    }
    enriched = []
    for machine in machines:
        if machine["record_id"]:
            if machine["run_is_stopped"] and machine["run_process_status"] == "paused":
                status = "中断中"
            else:
                status = "停止中" if machine["run_is_stopped"] else ("段取り中" if machine["run_work_phase"] == "setup" else "稼働中")
            product_no = machine["run_product_no"]
            customer = machine["run_customer"]
            product_name = machine["run_product_name"]
            process_no = machine["run_process_no"]
            process_name = machine["run_process_name"]
            operator_name = machine["run_operator_name"]
            start_at = machine["run_start_at"]
            stop_reason = machine["run_stop_reason"] or "-"
            planned_minutes = machine["run_planned_minutes"] or machine["event_planned_minutes"] or 0
            actual_minutes = math.ceil(
                max(0, (now - datetime.fromisoformat(start_at)).total_seconds()) / 60
            ) if start_at else None
        elif machine["event_type"] in {"setup_start", "alarm_start"}:
            status = EVENT_LABELS[machine["event_type"]]
            product_no = machine["event_product_no"]
            customer = machine["event_customer"]
            product_name = machine["event_product_name"]
            process_no = machine["event_process_no"]
            process_name = machine["event_process_name"]
            operator_name = machine["event_operator_name"]
            start_at = machine["event_created_at"]
            stop_reason = machine["event_note"] or "-"
            planned_minutes = machine["event_process_planned_minutes"] or 0
            actual_minutes = math.ceil(
                max(0, (now - datetime.fromisoformat(start_at)).total_seconds()) / 60
            ) if start_at else None
        else:
            status = "停止中"
            product_no = machine["last_product_no"] or machine["event_product_no"]
            customer = machine["last_customer"] or machine["event_customer"]
            product_name = machine["last_product_name"] or machine["event_product_name"]
            process_no = machine["last_process_no"] or machine["event_process_no"]
            process_name = machine["last_process_name"] or machine["event_process_name"]
            operator_name = machine["last_operator_name"] or machine["event_operator_name"]
            start_at = None
            stop_reason = machine["last_stop_note"] or machine["event_note"] or "-"
            planned_minutes = machine["last_planned_minutes"] or 0
            actual_minutes = machine["last_duration_minutes"]
        variance_minutes = (
            actual_minutes - planned_minutes
            if actual_minutes is not None and planned_minutes
            else machine["last_variance_minutes"]
        )
        rate = (
            achievement_rate(planned_minutes, actual_minutes)
            if actual_minutes is not None and planned_minutes
            else machine["last_achievement_rate"]
        )
        status_counts[status] = status_counts.get(status, 0) + 1
        enriched.append(
            {
                **dict(machine),
                "status": status,
                "status_class": status_classes[status],
                "product_no": product_no,
                "customer": customer,
                "product_name": product_name,
                "process_no": process_no,
                "process_name": process_name,
                "operator_name": operator_name,
                "start_at": start_at,
                "elapsed": format_elapsed(start_at, now),
                "stopped_at": machine["run_stopped_at"] if machine["record_id"] and machine["run_is_stopped"] else None,
                "stop_elapsed": format_elapsed(machine["run_stopped_at"], now) if machine["record_id"] and machine["run_is_stopped"] else "-",
                "is_stopped": bool(machine["record_id"] and machine["run_is_stopped"]),
                "stop_reason": stop_reason,
                "work_phase": machine["run_work_phase"] if machine["record_id"] else None,
                "work_phase_label": work_phase_label(machine["run_work_phase"]) if machine["record_id"] else "-",
                "is_paused": bool(machine["record_id"] and machine["run_is_stopped"] and machine["run_process_status"] == "paused"),
                "status_detail": f"{'中断中' if machine['run_is_stopped'] and machine['run_process_status'] == 'paused' else '停止中' if machine['run_is_stopped'] else '作業中'}（{work_phase_label(machine['run_work_phase'])}）" if machine["record_id"] else status,
                "planned_minutes": planned_minutes or "-",
                "actual_minutes": actual_minutes if actual_minutes is not None else "-",
                "variance_minutes": format_signed_minutes(variance_minutes),
                "achievement_rate": format_rate(rate),
            }
        )
    return enriched, status_counts


OPERATION_SUMMARY_SQL_BASE = """
        SELECT r.*, m.code AS machine_code, m.name AS machine_name,
               p.customer, p.product_no, p.name AS product_name, p.target_hours AS product_target_hours,
               pr.name AS process_name, pr.process_no,
               pr.target_hours AS process_target_hours,
               pr.planned_minutes AS process_planned_minutes,
               o.name AS operator_name
        FROM operation_records r
        JOIN machines m ON m.id = r.machine_id
        JOIN products p ON p.id = r.product_id
        JOIN processes pr ON pr.id = r.process_id
        JOIN operators o ON o.id = r.operator_id
        WHERE r.status = 'stopped'
        """
OPERATION_SUMMARY_SQL = OPERATION_SUMMARY_SQL_BASE + """
          AND datetime(r.end_at) >= datetime(?)
          AND datetime(r.end_at) < datetime(?)
        ORDER BY datetime(r.start_at), r.id
        """


def operation_summary_rows(start_day: date | None, end_day: date | None, product_no: str = "", product_name: str = ""):
    conditions = []
    params = []
    if start_day:
        conditions.append("datetime(r.end_at) >= datetime(?)")
        params.append(datetime.combine(start_day, time.min).strftime("%Y-%m-%d %H:%M:%S"))
    if end_day:
        end_exclusive = end_day + timedelta(days=1)
        conditions.append("datetime(r.end_at) < datetime(?)")
        params.append(datetime.combine(end_exclusive, time.min).strftime("%Y-%m-%d %H:%M:%S"))
    if product_no.strip():
        conditions.append("p.product_no LIKE ?")
        params.append(f"%{product_no.strip()}%")
    if product_name.strip():
        conditions.append("(p.name LIKE ? OR COALESCE(p.product_name, '') LIKE ?)")
        params.extend([f"%{product_name.strip()}%", f"%{product_name.strip()}%"])
    sql = OPERATION_SUMMARY_SQL_BASE
    if conditions:
        sql += "\n          AND " + "\n          AND ".join(conditions)
    sql += "\n        ORDER BY datetime(r.start_at), r.id\n        "
    return rows(
        sql,
        params,
    ), sql


def make_summary(group_key, records):
    summary = {}
    for record in records:
        key = record[group_key] or "未設定"
        if key not in summary:
            summary[key] = {"name": key, "setup": 0, "run": 0, "alarm": 0, "target": 0}
        summary[key]["run"] += record["duration_minutes"] or 0
        if group_key == "product_no":
            summary[key]["target"] += record["planned_minutes"] or record["process_planned_minutes"] or 0
        elif group_key == "process_name":
            summary[key]["target"] += record["planned_minutes"] or record["process_planned_minutes"] or 0
        elif group_key == "machine_code":
            summary[key]["target"] = 0
        elif group_key == "operator_name":
            summary[key]["target"] = 0
    for item in summary.values():
        item["actual"] = item["setup"] + item["run"] + item["alarm"]
        item["diff"] = item["actual"] - item["target"]
    return sorted(summary.values(), key=lambda item: item["name"])


def make_product_name_summary(records):
    summary = {}
    for record in records:
        key = record["product_id"]
        if key not in summary:
            summary[key] = {
                "product_id": key,
                "customer": record["customer"] or "未設定",
                "product_no": record["product_no"] or "未設定",
                "product_name": record["product_name"] or "未設定",
                "setup": 0,
                "run": 0,
                "alarm": 0,
                "target": 0,
            }
        summary[key]["run"] += record["duration_minutes"] or 0
        summary[key]["target"] += record["planned_minutes"] or record["process_planned_minutes"] or 0
    for item in summary.values():
        item["actual"] = item["setup"] + item["run"] + item["alarm"]
        item["diff"] = item["actual"] - item["target"]
    return sorted(summary.values(), key=lambda item: (item["customer"], item["product_no"], item["product_name"], item["product_id"]))


def minutes_between_text(start_text: str | None, end_text: str | None):
    try:
        start_at = datetime.fromisoformat(start_text)
        end_at = datetime.fromisoformat(end_text) if end_text else datetime.now()
    except (TypeError, ValueError):
        return 0
    return max(0, math.ceil((end_at - start_at).total_seconds() / 60))


def operation_downtime_logs(start_day: date | None, end_day: date | None, product_no: str = "", product_name: str = ""):
    conditions = ["ol.event_type IN ('stop_start', 'stop_resume', 'pause', 'resume')"]
    params = []
    if start_day:
        conditions.append("datetime(ol.event_time) >= datetime(?)")
        params.append(datetime.combine(start_day, time.min).strftime("%Y-%m-%d %H:%M:%S"))
    if end_day:
        conditions.append("datetime(ol.event_time) < datetime(?)")
        params.append(datetime.combine(end_day + timedelta(days=1), time.min).strftime("%Y-%m-%d %H:%M:%S"))
    if product_no.strip():
        conditions.append("p.product_no LIKE ?")
        params.append(f"%{product_no.strip()}%")
    if product_name.strip():
        conditions.append("p.name LIKE ?")
        params.append(f"%{product_name.strip()}%")
    return rows(
        f"""
        SELECT ol.*, p.customer, p.product_no, p.name AS product_name,
               pr.name AS process_name, pr.process_no,
               m.code AS machine_code, m.name AS machine_name,
               o.name AS operator_name,
               sr.name AS stop_reason_name, prr.name AS pause_reason_name
        FROM operation_logs ol
        JOIN products p ON p.id = ol.product_id
        JOIN processes pr ON pr.id = ol.process_id
        LEFT JOIN machines m ON m.id = ol.machine_id
        LEFT JOIN operators o ON o.id = ol.operator_id
        LEFT JOIN stop_reasons sr ON sr.id = ol.stop_reason_id
        LEFT JOIN pause_reasons prr ON prr.id = ol.pause_reason_id
        WHERE {' AND '.join(conditions)}
        ORDER BY ol.product_id, ol.process_id, ol.machine_id, datetime(ol.event_time), ol.id
        """,
        params,
    )


def downtime_minutes_by_product(start_day: date | None, end_day: date | None, product_no: str = "", product_name: str = ""):
    logs = operation_downtime_logs(start_day, end_day, product_no, product_name)
    totals = {}
    open_events = {}
    for log in logs:
        key = (log["product_id"], log["process_id"], log["machine_id"])
        event_type = log["event_type"]
        if event_type == "stop_start":
            open_events[(key, "stop")] = log
        elif event_type == "pause":
            open_events[(key, "pause")] = log
        elif event_type == "stop_resume" and (key, "stop") in open_events:
            started = open_events.pop((key, "stop"))
            totals[started["product_id"]] = totals.get(started["product_id"], 0) + minutes_between_text(started["event_time"], log["event_time"])
        elif event_type == "resume" and (key, "pause") in open_events:
            started = open_events.pop((key, "pause"))
            totals[started["product_id"]] = totals.get(started["product_id"], 0) + minutes_between_text(started["event_time"], log["event_time"])
    for started in open_events.values():
        totals[started["product_id"]] = totals.get(started["product_id"], 0) + minutes_between_text(started["event_time"], None)
    return totals


def process_breakdown_lines(setup_by_process: dict, run_by_process: dict):
    labels = sorted(set(setup_by_process) | set(run_by_process))
    return [
        {
            "process": label,
            "setup": setup_by_process.get(label, 0),
            "run": run_by_process.get(label, 0),
        }
        for label in labels
    ]


def make_product_performance_summary(records, downtime_by_product):
    summary = {}
    for record in records:
        key = record["product_id"]
        item = summary.setdefault(
            key,
            {
                "product_id": key,
                "customer": record["customer"] or "未設定",
                "product_no": record["product_no"] or "未設定",
                "product_name": record["product_name"] or "未設定",
                "setup": 0,
                "run": 0,
                "setup_by_process": {},
                "run_by_process": {},
                "stop_pause": 0,
                "target": 0,
            },
        )
        process_label = f"{record['process_no']} {record['process_name']}"
        minutes = record["duration_minutes"] or 0
        if record["work_phase"] == "setup":
            item["setup"] += minutes
            item["setup_by_process"][process_label] = item["setup_by_process"].get(process_label, 0) + minutes
        else:
            item["run"] += minutes
            item["run_by_process"][process_label] = item["run_by_process"].get(process_label, 0) + minutes
        item["target"] += record["planned_minutes"] or record["process_planned_minutes"] or 0
    for product_id, item in summary.items():
        item["stop_pause"] = downtime_by_product.get(product_id, 0)
        item["actual"] = item["setup"] + item["run"] + item["stop_pause"]
        item["diff"] = item["actual"] - item["target"]
        item["process_breakdown"] = process_breakdown_lines(item["setup_by_process"], item["run_by_process"])
    return sorted(summary.values(), key=lambda item: (item["customer"], item["product_no"], item["product_name"], item["product_id"]))


def make_job_performance_summary(product_rows):
    summary = {}
    for product in product_rows:
        key = product["product_no"]
        item = summary.setdefault(
            key,
            {
                "customer": product["customer"],
                "product_no": product["product_no"],
                "product_name": product["product_name"],
                "setup": 0,
                "run": 0,
                "setup_by_process": {},
                "run_by_process": {},
                "stop_pause": 0,
                "target": 0,
                "product_count": 0,
            },
        )
        item["product_count"] += 1
        if item["customer"] != product["customer"]:
            item["customer"] = "複数"
        if item["product_name"] != product["product_name"]:
            item["product_name"] = "複数品名"
        item["setup"] += product["setup"]
        item["run"] += product["run"]
        item["stop_pause"] += product["stop_pause"]
        item["target"] += product["target"]
        for line in product["process_breakdown"]:
            item["setup_by_process"][line["process"]] = item["setup_by_process"].get(line["process"], 0) + line["setup"]
            item["run_by_process"][line["process"]] = item["run_by_process"].get(line["process"], 0) + line["run"]
    for item in summary.values():
        item["actual"] = item["setup"] + item["run"] + item["stop_pause"]
        item["diff"] = item["actual"] - item["target"]
        item["process_breakdown"] = process_breakdown_lines(item["setup_by_process"], item["run_by_process"])
    return sorted(summary.values(), key=lambda item: item["product_no"])


def summary_query_string(start_date: str = "", end_date: str = "", product_no: str = "", product_name: str = ""):
    values = {
        "start_date": start_date or "",
        "end_date": end_date or "",
        "product_no": product_no.strip(),
        "product_name": product_name.strip(),
    }
    return urlencode({key: value for key, value in values.items() if value})


def summary_context(start_date: str | None, end_date: str | None, product_no: str = "", product_name: str = ""):
    has_text_filter = bool(product_no.strip() or product_name.strip())
    if not start_date and not end_date and not has_text_filter:
        start_day, end_day = current_month_dates()
    else:
        start_day = parse_date(start_date) if start_date else None
        end_day = parse_date(end_date) if end_date else None
        if start_day and end_day and end_day < start_day:
            start_day, end_day = end_day, start_day
    records, summary_sql = operation_summary_rows(start_day, end_day, product_no, product_name)
    downtime_by_product = downtime_minutes_by_product(start_day, end_day, product_no, product_name)
    by_product_name = make_product_performance_summary(records, downtime_by_product)
    by_product = make_job_performance_summary(by_product_name)
    by_process = make_summary("process_name", records)
    by_machine = make_summary("machine_code", records)
    by_operator = make_summary("operator_name", records)
    log_summary_debug(records, by_product_name, by_product, by_process, by_machine, by_operator, start_day, end_day, summary_sql)
    start_value = start_day.isoformat() if start_day else ""
    end_value = end_day.isoformat() if end_day else ""
    query = summary_query_string(start_value, end_value, product_no, product_name)
    return {
        "start_day": start_day,
        "end_day": end_day,
        "start_date": start_value,
        "end_date": end_value,
        "product_no": product_no.strip(),
        "product_name": product_name.strip(),
        "query": query,
        "records": records,
        "by_product_name": by_product_name,
        "by_product": by_product,
        "by_process": by_process,
        "by_machine": by_machine,
        "by_operator": by_operator,
        "summary_sql": summary_sql,
    }


def log_summary_debug(records, by_product_name, by_product, by_process, by_machine, by_operator, start_day, end_day, summary_sql=OPERATION_SUMMARY_SQL):
    record_ids = [record["id"] for record in records]
    duplicate_ids = sorted({record_id for record_id in record_ids if record_ids.count(record_id) > 1})
    summary_logger.info("=== 実績集計デバッグ開始 ===")
    summary_logger.info("集計対象レコード数: %s", len(records))
    summary_logger.info("集計期間: %s ～ %s", start_day.isoformat() if start_day else "未指定", end_day.isoformat() if end_day else "未指定")
    summary_logger.info("集計対象ユニークID数: %s", len(set(record_ids)))
    summary_logger.info("二重計上候補ID: %s", duplicate_ids if duplicate_ids else "なし")
    summary_logger.info("集計SQL:\n%s", summary_sql.strip())
    summary_logger.info(
        "集計対象レコード: %s",
        [
            {
                "id": record["id"],
                "product_id": record["product_id"],
                "customer": record["customer"],
                "product_no": record["product_no"],
                "product_name": record["product_name"],
                "process_name": record["process_name"],
                "machine_code": record["machine_code"],
                "operator_name": record["operator_name"],
                "duration_minutes": record["duration_minutes"],
                "planned_minutes": record["planned_minutes"],
                "status": record["status"],
            }
            for record in records
        ],
    )
    summary_logger.info("品名別集計結果: %s", by_product_name)
    summary_logger.info("工番別集計結果: %s", by_product)
    summary_logger.info("工程別集計結果: %s", by_process)
    summary_logger.info("機械別集計結果: %s", by_machine)
    summary_logger.info("作業者別集計結果: %s", by_operator)
    summary_logger.info("=== 実績集計デバッグ終了 ===")


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, machine_group: str = "all"):
    machines, status_counts = dashboard_data()
    selected_group = machine_group if machine_group in MACHINE_GROUPS else "all"
    prefix = MACHINE_GROUPS[selected_group]["prefix"]
    if prefix:
        machines = [machine for machine in machines if (machine["code"] or "").upper().startswith(prefix)]
    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "machines": machines,
            "status_counts": status_counts,
            "machine_groups": MACHINE_GROUPS,
            "selected_machine_group": selected_group,
            "pause_reasons": rows("SELECT * FROM pause_reasons WHERE is_active = 1 ORDER BY id"),
            "stop_reasons": rows("SELECT * FROM stop_reasons WHERE is_active = 1 ORDER BY id"),
        },
    )


def can_print_machine_qr(request: Request):
    # Keep the existing administrator-mode login usable while supporting
    # the new role-based smartphone/user login.
    user = current_user(request)
    return is_admin(request) or user_can(user, "manager", "admin", "president")


def ensure_machine_qr_value(machine_id: int):
    conn = get_db()
    try:
        machine = conn.execute("SELECT * FROM machines WHERE id = ?", (machine_id,)).fetchone()
        if not machine:
            return None
        value = machine["qr_code_value"] or f"MACHINE:{machine['id']}"
        if not machine["qr_code_value"]:
            conn.execute("UPDATE machines SET qr_code_value = ? WHERE id = ?", (value, machine_id))
            conn.commit()
        return dict(machine) | {"qr_code_value": value}
    finally:
        conn.close()


@app.get("/machines", response_class=HTMLResponse)
def machines_master_alias():
    return RedirectResponse("/masters/machines", status_code=303)


@app.get("/machines/qr-print", response_class=HTMLResponse)
def machine_qr_print_page(request: Request):
    if not can_print_machine_qr(request):
        return RedirectResponse("/masters/machines?error=qr_permission", status_code=303)
    machine_rows = rows("SELECT * FROM machines WHERE is_active = 1 ORDER BY display_order, code")
    machines = [ensure_machine_qr_value(machine["id"]) for machine in machine_rows]
    return templates.TemplateResponse("machine_qr_print.html", {"request": request, "machines": machines, "bulk": True})


@app.get("/machines/{machine_id}/qr", response_class=HTMLResponse)
@app.get("/masters/machines/{machine_id}/qr", response_class=HTMLResponse)
def machine_qr_page(request: Request, machine_id: int):
    if not can_print_machine_qr(request):
        return RedirectResponse("/masters/machines?error=qr_permission", status_code=303)
    machine = ensure_machine_qr_value(machine_id)
    if not machine:
        raise HTTPException(status_code=404, detail="Machine not found")
    return templates.TemplateResponse("machine_qr_print.html", {"request": request, "machines": [machine], "bulk": False})


@app.get("/machines/{machine_id}", response_class=HTMLResponse)
def machine_page(request: Request, machine_id: int):
    machine_rows = rows("SELECT * FROM machines WHERE id = ?", (machine_id,))
    if not machine_rows:
        raise HTTPException(status_code=404, detail="Machine not found")
    machine = machine_rows[0]
    return templates.TemplateResponse(
        "machine.html",
        {
            "request": request,
            "machine": machine,
            "active_record": get_active_record(machine_id),
            "products": rows("SELECT * FROM products WHERE is_active = 1 AND status = '進行中' ORDER BY customer, product_no, name, id"),
            "processes": rows(
                """
                SELECT pr.*, p.customer, p.product_no, p.name AS product_name
                FROM processes pr
                JOIN products p ON p.id = pr.product_id
                LEFT JOIN process_masters pm ON pm.id = pr.process_master_id
                WHERE COALESCE(pm.is_active, 1) = 1
                  AND p.is_active = 1
                  AND p.status = '進行中'
                ORDER BY p.customer, p.product_no, p.name, COALESCE(pr.process_no, pm.display_order), pr.process_no, pr.id
                """
            ),
            "operators": rows("SELECT * FROM operators WHERE is_active = 1 ORDER BY code"),
            "work_users": active_operator_candidates(),
            "logged_user": current_user(request),
            "pause_reasons": rows("SELECT * FROM pause_reasons WHERE is_active = 1 ORDER BY id"),
            "stop_reasons": rows("SELECT * FROM stop_reasons WHERE is_active = 1 ORDER BY id"),
            "records": rows(
                """
                SELECT r.*, p.product_no, pr.name AS process_name, pr.process_no, o.name AS operator_name
                FROM operation_records r
                JOIN products p ON p.id = r.product_id
                JOIN processes pr ON pr.id = r.process_id
                JOIN operators o ON o.id = r.operator_id
                WHERE r.machine_id = ?
                ORDER BY datetime(r.start_at) DESC, r.id DESC
                LIMIT 20
                """,
                (machine_id,),
            ),
        },
    )


@app.post("/operations/start")
def start_operation(
    request: Request,
    machine_id: int = Form(...),
    product_id: int = Form(...),
    process_id: int = Form(...),
    user_id: int = Form(...),
    work_phase: str = Form("machining"),
    note: str = Form(""),
):
    work_phase = valid_work_phase(work_phase)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        logged_user = current_user(request)
        if logged_user["role"] == "worker" and logged_user["id"] != user_id:
            conn.rollback()
            raise HTTPException(status_code=403, detail="Worker cannot select another user")
        work_user = work_user_allowed_for_process(conn, user_id, process_id)
        if not work_user or not work_user["operator_id"]:
            conn.rollback()
            return RedirectResponse(f"/machines/{machine_id}?error=operator_mismatch", status_code=303)
        operator_id = work_user["operator_id"]
        active_count = conn.execute(
            """
            SELECT COUNT(*) FROM operation_records
            WHERE machine_id = ? AND status = 'running'
            """,
            (machine_id,),
        ).fetchone()[0]
        if active_count:
            conn.rollback()
            return RedirectResponse(f"/machines/{machine_id}?error=already_running", status_code=303)

        process = conn.execute(
            """
            SELECT pr.id, pr.planned_minutes, pr.product_id AS actual_product_id,
                   pr.process_no, pr.name AS process_name,
                   p.status AS product_status
            FROM processes pr
            JOIN products p ON p.id = pr.product_id
            WHERE pr.id = ? AND p.is_active = 1
            """,
            (process_id,),
        ).fetchone()
        startup_logger.info(
            "operation start request form_product_id=%s form_process_id=%s actual_product_id=%s product_status=%s machine_id=%s user_id=%s work_phase=%s consistency=%s status_ok=%s",
            product_id,
            process_id,
            process["actual_product_id"] if process else None,
            process["product_status"] if process else None,
            machine_id,
            user_id,
            work_phase,
            bool(process and process["actual_product_id"] == product_id),
            bool(process and process["product_status"] == "進行中"),
        )
        if not process:
            conn.rollback()
            return RedirectResponse(f"/machines/{machine_id}?error=process_missing", status_code=303)
        if process["actual_product_id"] != product_id:
            conn.rollback()
            return RedirectResponse(f"/machines/{machine_id}?error=process_mismatch", status_code=303)
        if process["product_status"] != "進行中":
            conn.rollback()
            return RedirectResponse(f"/machines/{machine_id}?error=product_locked", status_code=303)
        planned_minutes = process["planned_minutes"] if process else 0
        start_event_type = "setup_start" if work_phase == "setup" else "process_start"
        conn.execute(
            """
            INSERT INTO operation_records(machine_id, product_id, process_id, operator_id, user_id, planned_minutes, work_phase, start_note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (machine_id, product_id, process_id, operator_id, user_id, planned_minutes, work_phase, note),
        )
        conn.execute(
            """
            INSERT INTO operation_events(machine_id, product_id, process_id, operator_id, user_id, event_type, work_phase, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (machine_id, product_id, process_id, operator_id, user_id, start_event_type, work_phase, note),
        )
        now_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            """
            INSERT INTO operation_logs(product_id, process_id, operator_id, user_id, machine_id, event_type, work_phase, event_time, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (product_id, process_id, operator_id, user_id, machine_id, start_event_type, work_phase, now_text, note or None),
        )
        conn.execute(
            """
            UPDATE processes
            SET progress_status = 'in_progress',
                current_status = ?,
                actual_start_time = COALESCE(actual_start_time, datetime('now', 'localtime')),
                started_at = COALESCE(started_at, datetime('now', 'localtime'))
            WHERE id = ?
            """,
            ("setup_running" if work_phase == "setup" else "processing", process_id),
        )
        conn.execute(
            """
            UPDATE machine_schedules
            SET status = 'in_progress',
                updated_at = datetime('now', 'localtime')
            WHERE process_id = ?
              AND machine_id = ?
              AND status IN ('not_started', 'delayed', 'on_hold')
            """,
            (process_id, machine_id),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        return RedirectResponse(f"/machines/{machine_id}?error=already_running", status_code=303)
    finally:
        conn.close()
    return RedirectResponse(f"/machines/{machine_id}", status_code=303)


@app.post("/operations/pause")
def pause_operation(
    machine_id: int = Form(...),
    pause_reason_id: str = Form(""),
    pause_reason_text: str = Form(""),
    note: str = Form(""),
):
    conn = get_db()
    try:
        conn.execute("BEGIN")
        active = conn.execute(
            """
            SELECT * FROM operation_records
            WHERE machine_id = ? AND status = 'running'
            ORDER BY datetime(start_at) DESC, id DESC
            LIMIT 1
            """,
            (machine_id,),
        ).fetchone()
        if not active:
            conn.rollback()
            return RedirectResponse(f"/machines/{machine_id}?error=no_running_record", status_code=303)
        if active["is_stopped"]:
            conn.rollback()
            return RedirectResponse(f"/machines/{machine_id}?error=already_stopped", status_code=303)
        paused_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        reason = pause_reason_text.strip() or note.strip() or "中断"
        conn.execute(
            """
            UPDATE operation_records
            SET is_stopped = 1, stopped_at = ?, stop_reason_text = ?,
                updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (paused_at, reason, active["id"]),
        )
        conn.execute(
            """
            INSERT INTO operation_events(machine_id, product_id, process_id, operator_id, user_id, event_type, work_phase, note)
            VALUES (?, ?, ?, ?, ?, 'pause', ?, ?)
            """,
            (machine_id, active["product_id"], active["process_id"], active["operator_id"], active["user_id"], active["work_phase"], reason),
        )
        conn.execute(
            """
            INSERT INTO operation_logs(product_id, process_id, operator_id, user_id, machine_id, event_type, work_phase, event_time,
                                       pause_reason_id, pause_reason_text, note)
            VALUES (?, ?, ?, ?, ?, 'pause', ?, ?, ?, ?, ?)
            """,
            (
                active["product_id"],
                active["process_id"],
                active["operator_id"],
                active["user_id"],
                machine_id,
                active["work_phase"],
                paused_at,
                int(pause_reason_id) if pause_reason_id else None,
                reason,
                note.strip() or None,
            ),
        )
        conn.execute(
            "UPDATE processes SET current_status='paused', paused_from_status=?, progress_status='on_hold', updated_at=datetime('now','localtime') WHERE id=?",
            ("setup_running" if active["work_phase"] == "setup" else "processing", active["process_id"]),
        )
        conn.execute(
            "UPDATE machine_schedules SET status='on_hold', updated_at=datetime('now','localtime') WHERE process_id=? AND machine_id=? AND status <> 'completed'",
            (active["process_id"], machine_id),
        )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(f"/machines/{machine_id}", status_code=303)


@app.post("/operations/stop")
def stop_operation(
    machine_id: int = Form(...),
    stop_reason_id: str = Form(""),
    stop_reason_text: str = Form(""),
    note: str = Form(""),
):
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute(
            """
            SELECT * FROM operation_records
            WHERE machine_id = ? AND status = 'running'
            ORDER BY datetime(start_at) DESC, id DESC
            LIMIT 1
            """,
            (machine_id,),
        ).fetchone()
        if not active:
            conn.rollback()
            return RedirectResponse(f"/machines/{machine_id}?error=no_running_record", status_code=303)
        if active["is_stopped"]:
            conn.rollback()
            return RedirectResponse(f"/machines/{machine_id}?error=already_stopped", status_code=303)

        stopped_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        reason = stop_reason_text.strip() or note.strip() or "停止"
        conn.execute(
            """
            UPDATE operation_records
            SET is_stopped = 1, stopped_at = ?, stop_reason_text = ?,
                updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (stopped_at, reason, active["id"]),
        )
        conn.execute(
            """
            INSERT INTO operation_events(machine_id, product_id, process_id, operator_id, user_id, event_type, work_phase, note)
            VALUES (?, ?, ?, ?, ?, 'stop', ?, ?)
            """,
            (
                active["machine_id"],
                active["product_id"],
                active["process_id"],
                active["operator_id"],
                active["user_id"], active["work_phase"], reason,
            ),
        )
        conn.execute(
            """
            UPDATE processes
            SET current_status = 'stopped', stopped_from_status = ?,
                stop_reason_text = ?, progress_status = 'on_hold'
            WHERE id = ?
            """,
            ("setup_running" if active["work_phase"] == "setup" else "processing", reason, active["process_id"]),
        )
        conn.execute(
            """
            UPDATE machine_schedules
            SET status = 'on_hold',
                updated_at = datetime('now', 'localtime')
            WHERE process_id = ?
              AND machine_id = ?
              AND status <> 'completed'
            """,
            (active["process_id"], active["machine_id"]),
        )
        conn.execute("""INSERT INTO operation_logs(product_id, process_id, operator_id, user_id, machine_id, event_type, work_phase, event_time, stop_reason_id, stop_reason_text, note)
                        VALUES (?, ?, ?, ?, ?, 'stop_start', ?, ?, ?, ?, ?)""",
                     (active["product_id"], active["process_id"], active["operator_id"], active["user_id"], active["machine_id"], active["work_phase"], stopped_at,
                      int(stop_reason_id) if stop_reason_id else None, reason, note.strip() or None))
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(f"/machines/{machine_id}", status_code=303)


@app.post("/operations/resume")
def resume_operation(machine_id: int = Form(...), work_phase: str = Form("machining")):
    work_phase = valid_work_phase(work_phase)
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        record = conn.execute(
            """
            SELECT r.*, pr.current_status, pr.paused_from_status, pr.stopped_from_status
            FROM operation_records r
            JOIN processes pr ON pr.id = r.process_id
            WHERE r.machine_id = ? AND r.status = 'running' AND r.is_stopped = 1
            ORDER BY r.id DESC LIMIT 1
            """,
            (machine_id,),
        ).fetchone()
        if not record:
            conn.rollback()
            return RedirectResponse(f"/machines/{machine_id}?error=no_stopped_record", status_code=303)
        resumed_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        was_paused = record["current_status"] == "paused"
        resume_event = "resume" if was_paused else "stop_resume"
        next_status = record["paused_from_status"] if was_paused else record["stopped_from_status"]
        next_status = next_status or ("setup_running" if work_phase == "setup" else "processing")
        conn.execute("UPDATE operation_records SET is_stopped=0, stopped_at=NULL, stop_reason_text=NULL, work_phase=?, updated_at=datetime('now','localtime') WHERE id=?", (work_phase, record["id"]))
        conn.execute("UPDATE processes SET current_status=?, paused_from_status=NULL, stopped_from_status=NULL, progress_status='in_progress' WHERE id=?", (next_status, record["process_id"]))
        conn.execute("UPDATE machine_schedules SET status='in_progress', updated_at=datetime('now','localtime') WHERE process_id=? AND machine_id=? AND status='on_hold'", (record["process_id"], machine_id))
        conn.execute("INSERT INTO operation_events(machine_id,product_id,process_id,operator_id,user_id,event_type,work_phase,note) VALUES (?,?,?,?,?, 'resume', ?, '')", (machine_id, record["product_id"], record["process_id"], record["operator_id"], record["user_id"], work_phase))
        conn.execute(
            "INSERT INTO operation_logs(product_id,process_id,operator_id,user_id,machine_id,event_type,work_phase,event_time,note) VALUES (?,?,?,?,?, ?, ?, ?, '')",
            (record["product_id"], record["process_id"], record["operator_id"], record["user_id"], machine_id, resume_event, work_phase, resumed_at),
        )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(f"/machines/{machine_id}", status_code=303)


@app.post("/operations/finish")
def finish_operation(machine_id: int = Form(...), note: str = Form("")):
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        record = conn.execute(
            """
            SELECT r.*, pr.current_status AS process_current_status
            FROM operation_records r
            JOIN processes pr ON pr.id = r.process_id
            WHERE r.machine_id = ? AND r.status = 'running'
            ORDER BY datetime(r.start_at) DESC, r.id DESC
            LIMIT 1
            """,
            (machine_id,),
        ).fetchone()
        if not record:
            conn.rollback()
            return RedirectResponse(f"/machines/{machine_id}?error=no_running_record", status_code=303)
        finished_at_dt = datetime.now()
        finished_at = finished_at_dt.strftime("%Y-%m-%d %H:%M:%S")
        if record["is_stopped"] and record["process_current_status"] == "stopped":
            conn.execute(
                """
                INSERT INTO operation_logs(product_id, process_id, operator_id, user_id, machine_id, event_type, work_phase, event_time, note)
                VALUES (?, ?, ?, ?, ?, 'stop_resume', ?, ?, ?)
                """,
                (
                    record["product_id"],
                    record["process_id"],
                    record["operator_id"],
                    record["user_id"],
                    machine_id,
                    record["work_phase"],
                    finished_at,
                    "停止中に終了",
                ),
            )
        duration = calculate_record_minutes(conn, record, finished_at_dt)
        planned = record["planned_minutes"] or 0
        variance = duration - planned if planned else None
        rate = achievement_rate(planned, duration) if planned else None
        stop_note = note.strip() or record["stop_reason_text"] or None
        finish_event_type = "setup_finish" if record["work_phase"] == "setup" else "process_finish"
        conn.execute(
            """
            UPDATE operation_records
            SET end_at = ?, duration_minutes = ?, variance_minutes = ?,
                achievement_rate = ?, status = 'stopped', is_stopped = 0,
                stopped_at = NULL, stop_note = ?, updated_at = datetime('now','localtime')
            WHERE id = ?
            """,
            (finished_at, duration, variance, rate, stop_note, record["id"]),
        )
        conn.execute(
            """
            INSERT INTO operation_events(machine_id, product_id, process_id, operator_id, user_id, event_type, work_phase, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (machine_id, record["product_id"], record["process_id"], record["operator_id"], record["user_id"], finish_event_type, record["work_phase"], note.strip() or None),
        )
        conn.execute(
            """
            INSERT INTO operation_logs(product_id, process_id, operator_id, user_id, machine_id, event_type, work_phase, event_time, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (record["product_id"], record["process_id"], record["operator_id"], record["user_id"], machine_id, finish_event_type, record["work_phase"], finished_at, note.strip() or None),
        )
        conn.execute(
            """
            UPDATE processes
            SET current_status = 'finished',
                progress_status = 'completed',
                actual_end_time = ?,
                completed_at = ?,
                paused_from_status = NULL,
                stopped_from_status = NULL,
                stop_reason_text = NULL,
                updated_at = datetime('now','localtime')
            WHERE id = ?
            """,
            (finished_at, finished_at, record["process_id"]),
        )
        conn.execute(
            """
            UPDATE machine_schedules
            SET status = 'completed', updated_at = datetime('now','localtime')
            WHERE process_id = ? AND machine_id = ?
            """,
            (record["process_id"], machine_id),
        )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(f"/machines/{machine_id}", status_code=303)


@app.post("/events")
def create_event(
    machine_id: int = Form(...),
    event_type: str = Form(...),
    product_id: str = Form(""),
    process_id: str = Form(""),
    operator_id: str = Form(""),
    note: str = Form(""),
):
    execute(
        """
        INSERT INTO operation_events(machine_id, product_id, process_id, operator_id, event_type, note)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            machine_id,
            int(product_id) if product_id else None,
            int(process_id) if process_id else None,
            int(operator_id) if operator_id else None,
            event_type,
            note,
        ),
    )
    return RedirectResponse(f"/machines/{machine_id}", status_code=303)


@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request, error: str = ""):
    if not is_admin(request):
        raise HTTPException(status_code=403, detail="Admin role required")
    return RedirectResponse("/masters/users", status_code=303)


@app.post("/admin")
def admin_login():
    return RedirectResponse("/login", status_code=303)


@app.post("/admin/logout")
def admin_logout():
    return RedirectResponse("/logout", status_code=303)


@app.post("/products/{product_id}/delete")
def delete_product(product_id: int, request: Request, delete_reason: str = Form(...)):
    user = current_user(request)
    if not user_can(user, "manager", "admin"):
        return RedirectResponse(f"/products/{product_id}?error=product_delete_permission", status_code=303)
    delete_reason = delete_reason.strip()
    if not delete_reason:
        return RedirectResponse(f"/products/{product_id}?error=delete_reason_required", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        result = delete_product_cascade(conn, product_id, user.get("login_id") or user.get("username") or str(user.get("id")), delete_reason)
        if not result["ok"]:
            conn.rollback()
            target = "/products" if result["reason"] == "product_missing" else f"/products/{product_id}"
            return RedirectResponse(f"{target}?error={result['reason']}", status_code=303)
        conn.commit()
    except Exception:
        conn.rollback()
        startup_logger.exception("product delete failed product_id=%s", product_id)
        return RedirectResponse(f"/products/{product_id}?error=product_delete_failed", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/products?status_filter=all", status_code=303)


@app.post("/products/{product_id}/cancel")
def cancel_product(
    product_id: int,
    request: Request,
    cancel_reason: str = Form(...),
    cancel_note: str = Form(""),
):
    user = current_user(request)
    if not user_can(user, "manager", "admin"):
        return RedirectResponse(f"/products/{product_id}?error=product_cancel_permission", status_code=303)
    reason = (cancel_reason or "").strip()
    note = (cancel_note or "").strip()
    if not reason:
        return RedirectResponse(f"/products/{product_id}?error=product_cancel_reason_required", status_code=303)
    full_reason = f"{reason}: {note}" if note else reason
    conn = get_db()
    try:
        conn.execute("BEGIN")
        product = conn.execute("SELECT * FROM products WHERE id = ? AND is_active = 1", (product_id,)).fetchone()
        if not product:
            conn.rollback()
            return RedirectResponse("/products?error=product_missing", status_code=303)
        counts = product_delete_related_counts(conn, product_id)
        startup_logger.info(
            "product cancel product_id=%s customer=%s job_no=%s product_name=%s counts=%s user=%s reason=%s",
            product_id,
            product["customer"],
            product["product_no"],
            product["name"],
            counts,
            user.get("login_id") or user.get("username") or user.get("id"),
            full_reason,
        )
        before = dict(product)
        conn.execute(
            """
            UPDATE products
            SET status = 'キャンセル',
                is_cancelled = 1,
                cancelled_at = CURRENT_TIMESTAMP,
                cancelled_by = ?,
                cancel_reason = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (user.get("id") if user else None, full_reason, product_id),
        )
        conn.execute(
            """
            UPDATE machine_schedules
            SET status = 'on_hold', updated_at = CURRENT_TIMESTAMP
            WHERE product_id = ? AND status NOT IN ('completed', 'on_hold')
            """,
            (product_id,),
        )
        after = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        write_audit(conn, user, "product_cancel", "products", product_id, before=before, after=dict(after), reason=full_reason)
        conn.commit()
    except Exception:
        conn.rollback()
        startup_logger.exception("product cancel failed product_id=%s", product_id)
        return RedirectResponse(f"/products/{product_id}?error=product_cancel_failed", status_code=303)
    finally:
        conn.close()
    return RedirectResponse(f"/products/{product_id}?cancelled=product", status_code=303)


@app.post("/admin/sample-products/delete")
def delete_sample_products(request: Request, delete_reason: str = Form(...)):
    if not is_admin(request):
        raise HTTPException(status_code=403, detail="Admin mode required")
    delete_reason = delete_reason.strip()
    if not delete_reason:
        return RedirectResponse("/admin?error=delete_reason_required", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        sample_ids = [
            row["id"]
            for row in conn.execute("SELECT id FROM products WHERE is_sample = 1 ORDER BY id").fetchall()
        ]
        blocked = []
        for product_id in sample_ids:
            result = delete_product_cascade(conn, product_id, ADMIN_USER, delete_reason)
            if not result["ok"]:
                blocked.append({"product_id": product_id, "reason": result["reason"], "counts": result["counts"]})
        if blocked:
            startup_logger.info("sample product delete skipped blocked=%s", blocked)
        conn.commit()
    except Exception:
        conn.rollback()
        startup_logger.exception("sample product delete failed")
        return RedirectResponse("/admin?error=product_delete_failed", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/admin", status_code=303)


@app.get("/products", response_class=HTMLResponse)
def products_page(
    request: Request,
    product_no: str = "",
    customer: str = "",
    name: str = "",
    due_date: str = "",
    start_date: str = "",
    end_date: str = "",
    status_filter: str = "active_hold",
):
    search = {
        "product_no": product_no.strip(),
        "customer": customer.strip(),
        "name": name.strip(),
        "due_date": due_date.strip(),
        "start_date": start_date.strip(),
        "end_date": end_date.strip(),
        "status_filter": status_filter,
    }
    return templates.TemplateResponse(
        "products.html",
        {
            "request": request,
            "products": product_progress_rows(search),
            "search": search,
            "admin_mode": is_admin(request),
            "can_delete_product": user_can(current_user(request), "manager", "admin"),
            "can_edit": current_user(request)["role"] != "worker",
            "can_quick_edit_product": user_can(current_user(request), "manager", "admin", "office"),
            "status_filters": [
                ("active_hold", "進行中＋保留"),
                ("in_progress", "進行中のみ"),
                ("completed", "完了のみ"),
                ("on_hold", "保留のみ"),
                ("canceled", "キャンセルのみ"),
                ("all", "全件表示"),
            ],
        },
    )


@app.post("/products")
def add_product(
    product_no: str = Form(...),
    name: str = Form(...),
    customer: str = Form(""),
    quantity: int = Form(1),
    material_arrival_date: str = Form(""),
    due_date: str = Form(""),
    note: str = Form(""),
    target_hours: float = Form(0),
):
    product_no = product_no.strip()
    name = name.strip()
    customer = customer.strip()
    if rows(
        """
        SELECT id FROM products
        WHERE is_active = 1
          AND COALESCE(customer, '') = COALESCE(?, '')
          AND product_no = ?
          AND name = ?
        LIMIT 1
        """,
        (customer, product_no, name),
    ):
        return RedirectResponse("/products?error=duplicate_product", status_code=303)
    try:
        execute(
            """
            INSERT INTO products(product_no, job_no, name, product_name, customer, quantity, material_arrival_date, due_date, note, target_hours, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now', 'localtime'))
            """,
            (product_no, product_no, name, name, customer, quantity, material_arrival_date or None, due_date or None, note, target_hours),
        )
    except sqlite3.IntegrityError:
        return RedirectResponse("/products?error=duplicate_product", status_code=303)
    ensure_standard_processes()
    return RedirectResponse("/products", status_code=303)


@app.post("/products/{product_id}/status")
def update_product_status(product_id: int, status: str = Form(...)):
    if status not in PRODUCT_STATUSES:
        return RedirectResponse("/products?error=invalid_status", status_code=303)
    if status == "キャンセル":
        return RedirectResponse(f"/products/{product_id}?error=product_cancel_reason_required", status_code=303)
    product = rows("SELECT id FROM products WHERE id = ? AND is_active = 1", (product_id,))
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            UPDATE products
            SET status = ?,
                is_cancelled = CASE WHEN ? = 'キャンセル' THEN 1 ELSE 0 END,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (status, status, product_id),
        )
        if status == "完了":
            conn.execute(
                """
                UPDATE machine_schedules
                SET status = 'completed', updated_at = datetime('now', 'localtime')
                WHERE product_id = ? AND status <> 'completed'
                """,
                (product_id,),
            )
        elif status == "保留":
            conn.execute(
                """
                UPDATE machine_schedules
                SET status = 'on_hold', updated_at = datetime('now', 'localtime')
                WHERE product_id = ? AND status NOT IN ('completed', 'on_hold')
                """,
                (product_id,),
            )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse("/products", status_code=303)


@app.post("/products/{product_id}/edit")
def edit_product(
    product_id: int,
    request: Request,
    customer: str = Form(""),
    product_no: str = Form(...),
    name: str = Form(...),
    quantity: int = Form(1),
    material_arrival_date: str = Form(""),
    due_date: str = Form(""),
    status: str = Form("進行中"),
    note: str = Form(""),
):
    user = current_user(request)
    if not user_can(user, "manager", "admin", "office"):
        return RedirectResponse(f"/products/{product_id}?error=product_edit_permission", status_code=303)
    customer = customer.strip()
    product_no = product_no.strip()
    name = name.strip()
    if not product_no or not name or status not in PRODUCT_STATUSES:
        return RedirectResponse(f"/products/{product_id}?error=product_edit_invalid", status_code=303)
    if status == "キャンセル":
        return RedirectResponse(f"/products/{product_id}?error=product_cancel_reason_required", status_code=303)
    product = rows("SELECT * FROM products WHERE id = ? AND is_active = 1", (product_id,))
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    duplicate = rows(
        """
        SELECT id FROM products
        WHERE is_active = 1
          AND id <> ?
          AND COALESCE(customer, '') = COALESCE(?, '')
          AND product_no = ?
          AND name = ?
        LIMIT 1
        """,
        (product_id, customer, product_no, name),
    )
    if duplicate:
        return RedirectResponse(f"/products/{product_id}?error=duplicate_product", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        before = dict(product[0])
        conn.execute(
            """
            UPDATE products
            SET customer = ?,
                product_no = ?,
                job_no = ?,
                name = ?,
                product_name = ?,
                quantity = ?,
                material_arrival_date = ?,
                due_date = ?,
                status = ?,
                is_cancelled = 0,
                cancelled_at = NULL,
                cancelled_by = NULL,
                cancel_reason = NULL,
                note = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                customer,
                product_no,
                product_no,
                name,
                name,
                quantity,
                material_arrival_date or None,
                due_date or None,
                status,
                note.strip(),
                product_id,
            ),
        )
        after = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        write_audit(conn, user, "product_edit", "products", product_id, before=before, after=dict(after), reason="工番詳細画面から工番情報編集")
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(f"/products/{product_id}?updated=product", status_code=303)


@app.post("/products/{product_id}/quick-edit")
def quick_edit_product(
    product_id: int,
    request: Request,
    quantity: int = Form(...),
    material_arrival_date: str = Form(""),
    due_date: str = Form(""),
    return_to: str = Form("/products"),
):
    user = current_user(request)
    destination = safe_return_path(return_to, "/products")
    if not user_can(user, "manager", "admin", "office"):
        return RedirectResponse(add_query_param(destination, "error", "product_edit_permission"), status_code=303)
    if quantity < 1:
        return RedirectResponse(add_query_param(destination, "error", "product_edit_invalid"), status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        product = conn.execute("SELECT * FROM products WHERE id = ? AND is_active = 1", (product_id,)).fetchone()
        if not product:
            conn.rollback()
            return RedirectResponse(add_query_param(destination, "error", "product_missing"), status_code=303)
        before = dict(product)
        conn.execute(
            """
            UPDATE products
            SET quantity = ?,
                material_arrival_date = ?,
                due_date = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (quantity, material_arrival_date or None, due_date or None, product_id),
        )
        after = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        write_audit(
            conn,
            user,
            "product_quick_edit",
            "products",
            product_id,
            before=before,
            after=dict(after),
            reason="products list quick edit",
        )
        conn.commit()
    except Exception:
        conn.rollback()
        startup_logger.exception("product quick edit failed product_id=%s", product_id)
        return RedirectResponse(add_query_param(destination, "error", "product_edit_failed"), status_code=303)
    finally:
        conn.close()
    return RedirectResponse(add_query_param(destination, "updated", "product"), status_code=303)


@app.get("/products/{product_id}", response_class=HTMLResponse)
def product_detail_page(request: Request, product_id: int):
    user = current_user(request)
    detail = product_detail_data(product_id)
    return templates.TemplateResponse(
        "product_detail.html",
        {"request": request, "admin_mode": is_admin(request),
         "can_edit": user["role"] != "worker",
         "can_edit_product": user_can(user, "manager", "admin", "office"),
         "can_delete_product": user_can(user, "manager", "admin"),
         "can_delete_process": user_can(user, "manager", "admin"),
         "can_edit_process": user_can(user, "manager", "admin"),
         "product_statuses": PRODUCT_STATUSES,
         "templates": rows("SELECT * FROM process_templates WHERE is_active = 1 ORDER BY name"),
         "process_masters": rows("SELECT * FROM process_masters WHERE is_active = 1 ORDER BY display_order, name"),
         "machines": rows("SELECT * FROM machines WHERE is_active = 1 ORDER BY display_order, code"), **detail},
    )


@app.post("/products/{product_id}/processes")
def add_product_process(product_id: int, request: Request, process_master_id: str = Form(...), planned_minutes: int = Form(0), default_machine_id: str = Form("")):
    if current_user(request)["role"] == "worker":
        raise HTTPException(status_code=403, detail="Worker cannot add process")
    product = rows("SELECT id, status FROM products WHERE id = ? AND is_active = 1", (product_id,))
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    if product[0]["status"] != "進行中":
        return RedirectResponse(f"/products/{product_id}?error=product_locked", status_code=303)
    submitted_process_master_id = process_master_id.strip()
    if not submitted_process_master_id.isdigit():
        startup_logger.warning("process add rejected product_id=%s submitted_process_master_id=%r reason=process_required", product_id, process_master_id)
        return RedirectResponse(f"/products/{product_id}?error=process_required", status_code=303)
    process_master_id = int(submitted_process_master_id)
    master = rows("SELECT * FROM process_masters WHERE id = ? AND is_active = 1", (process_master_id,))
    if not master:
        startup_logger.warning("process add rejected product_id=%s process_master_id=%s reason=missing_master", product_id, process_master_id)
        return RedirectResponse(f"/products/{product_id}?error=process", status_code=303)
    # 工程番号は名称の固定表ではなく、選択した工程マスタの表示順を正とする。
    # これによりプルダウンで選んだIDと保存する工程番号が常に一対一になる。
    process_no = int(master[0]["display_order"] or 0)
    if process_no <= 0:
        startup_logger.warning("process add rejected product_id=%s process_master_id=%s reason=invalid_process_order", product_id, process_master_id)
        return RedirectResponse(f"/products/{product_id}?error=process", status_code=303)
    existing = rows(
        """
        SELECT id, process_no, process_master_id
        FROM processes
        WHERE product_id = ?
          AND (process_no = ? OR process_master_id = ?)
        LIMIT 1
        """,
        (product_id, process_no, process_master_id),
    )
    all_product_processes = rows(
        """
        SELECT id, process_no, process_master_id, name
        FROM processes
        WHERE product_id = ?
        ORDER BY process_no, id
        """,
        (product_id,),
    )
    duplicate_detail = None
    if existing:
        duplicate_row = rows("SELECT id, process_no, process_master_id, name FROM processes WHERE id = ?", (existing[0]["id"],))
        duplicate_detail = dict(duplicate_row[0]) if duplicate_row else dict(existing[0])
    startup_logger.info(
        "process add request product_id=%s submitted_process_master_id=%r selected_master_name=%s selected_master_display_order=%s save_process_no=%s save_process_name=%s duplicate=%s product_processes=%s",
        product_id,
        submitted_process_master_id,
        master[0]["name"],
        master[0]["display_order"],
        process_no,
        master[0]["name"],
        duplicate_detail,
        [dict(row) for row in all_product_processes],
    )
    if existing:
        return RedirectResponse(f"/products/{product_id}?error=duplicate_process", status_code=303)
    try:
        execute("""INSERT INTO processes(product_id, process_master_id, process_no, name, planned_minutes, target_hours, default_machine_id, current_status, progress_status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'not_started', 'not_started')""", (product_id, process_master_id, process_no, master[0]["name"], planned_minutes, planned_minutes / 60 if planned_minutes else 0, int(default_machine_id) if default_machine_id else None))
    except sqlite3.IntegrityError:
        return RedirectResponse(f"/products/{product_id}?error=duplicate_process", status_code=303)
    return RedirectResponse(f"/products/{product_id}", status_code=303)


@app.post("/products/{product_id}/processes/{process_id}/edit")
def edit_product_process(
    product_id: int,
    process_id: int,
    request: Request,
    process_master_id: str = Form(...),
    process_no: str = Form(""),
    planned_minutes: int = Form(0),
    default_machine_id: str = Form(""),
    note: str = Form(""),
):
    user = current_user(request)
    if not user_can(user, "manager", "admin"):
        return RedirectResponse(f"/products/{product_id}?error=process_edit_permission", status_code=303)
    submitted_process_master_id = process_master_id.strip()
    if not submitted_process_master_id.isdigit():
        return RedirectResponse(f"/products/{product_id}?error=process_required", status_code=303)
    master = rows("SELECT * FROM process_masters WHERE id = ? AND is_active = 1", (int(submitted_process_master_id),))
    if not master:
        return RedirectResponse(f"/products/{product_id}?error=process", status_code=303)
    try:
        requested_process_no = int(process_no) if str(process_no).strip() else int(master[0]["display_order"] or 0)
    except ValueError:
        return RedirectResponse(f"/products/{product_id}?error=process", status_code=303)
    if requested_process_no <= 0:
        return RedirectResponse(f"/products/{product_id}?error=process", status_code=303)

    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        process = conn.execute("SELECT * FROM processes WHERE id = ?", (process_id,)).fetchone()
        if not process:
            conn.rollback()
            return RedirectResponse(f"/products/{product_id}?error=process_missing", status_code=303)
        if process["product_id"] != product_id:
            conn.rollback()
            return RedirectResponse(f"/products/{product_id}?error=process_mismatch", status_code=303)

        has_records = conn.execute("SELECT 1 FROM operation_records WHERE process_id = ? LIMIT 1", (process_id,)).fetchone()
        has_logs = conn.execute("SELECT 1 FROM operation_logs WHERE process_id = ? LIMIT 1", (process_id,)).fetchone()
        has_events = conn.execute("SELECT 1 FROM operation_events WHERE process_id = ? LIMIT 1", (process_id,)).fetchone()
        identity_locked = bool(has_records or has_logs or has_events or process["current_status"] != "not_started" or process["progress_status"] == "completed")
        master_changed = int(submitted_process_master_id) != (process["process_master_id"] or 0)
        process_no_changed = requested_process_no != (process["process_no"] or 0)
        if identity_locked and (master_changed or process_no_changed):
            conn.rollback()
            return RedirectResponse(f"/products/{product_id}?error=process_edit_locked", status_code=303)

        if not identity_locked:
            duplicate = conn.execute(
                """
                SELECT id FROM processes
                WHERE product_id = ?
                  AND id <> ?
                  AND (process_no = ? OR process_master_id = ?)
                LIMIT 1
                """,
                (product_id, process_id, requested_process_no, int(submitted_process_master_id)),
            ).fetchone()
            if duplicate:
                conn.rollback()
                return RedirectResponse(f"/products/{product_id}?error=duplicate_process", status_code=303)
            next_master_id = int(submitted_process_master_id)
            next_process_no = requested_process_no
            next_name = master[0]["name"]
        else:
            next_master_id = process["process_master_id"]
            next_process_no = process["process_no"]
            next_name = process["name"]

        before = dict(process)
        conn.execute(
            """
            UPDATE processes
            SET process_master_id = ?,
                process_no = ?,
                name = ?,
                planned_minutes = ?,
                target_hours = ?,
                default_machine_id = ?,
                note = ?,
                updated_at = datetime('now', 'localtime')
            WHERE id = ? AND product_id = ?
            """,
            (
                next_master_id,
                next_process_no,
                next_name,
                planned_minutes,
                planned_minutes / 60 if planned_minutes else 0,
                int(default_machine_id) if default_machine_id else None,
                note.strip(),
                process_id,
                product_id,
            ),
        )
        after = conn.execute("SELECT * FROM processes WHERE id = ?", (process_id,)).fetchone()
        write_audit(conn, user, "process_edit", "processes", process_id, before=before, after=dict(after), reason="工番詳細画面から工程編集")
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(f"/products/{product_id}?updated=process#process-{process_id}", status_code=303)


@app.post("/products/{product_id}/processes/{process_id}/delete")
def delete_product_process(product_id: int, process_id: int, request: Request):
    user = current_user(request)
    if not user_can(user, "manager", "admin"):
        return RedirectResponse(f"/products/{product_id}?error=process_delete_permission", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        process = conn.execute(
            "SELECT * FROM processes WHERE id = ?",
            (process_id,),
        ).fetchone()
        if not process:
            conn.rollback()
            return RedirectResponse(f"/products/{product_id}?error=process_missing", status_code=303)
        if process["product_id"] != product_id:
            conn.rollback()
            return RedirectResponse(f"/products/{product_id}?error=process_mismatch", status_code=303)
        counts = process_related_counts(conn, process_id, product_id)
        block_reason = process_delete_block_reason(counts)
        log_process_operation("delete", user, process, counts, "blocked" if block_reason else "allowed", block_reason)
        if block_reason:
            conn.rollback()
            return RedirectResponse(f"/products/{product_id}?error={block_reason}", status_code=303)
        before = dict(process)
        conn.execute("DELETE FROM processes WHERE id = ?", (process_id,))
        write_audit(conn, user, "process_delete", "processes", process_id, before=before, reason="工番詳細画面から工程削除")
        conn.commit()
    except Exception:
        conn.rollback()
        startup_logger.exception("process delete failed product_id=%s process_id=%s", product_id, process_id)
        return RedirectResponse(f"/products/{product_id}?error=process_delete_failed", status_code=303)
    finally:
        conn.close()
    return RedirectResponse(f"/products/{product_id}?deleted=process", status_code=303)


@app.get("/processes", response_class=HTMLResponse)
def processes_page(request: Request):
    return RedirectResponse("/products", status_code=303)


@app.post("/processes")
def add_process(
    product_id: int = Form(...),
    process_no: int = Form(...),
    process_master_id: int = Form(...),
    planned_minutes: int = Form(0),
    default_machine_id: str = Form(""),
):
    product = rows("SELECT status FROM products WHERE id = ? AND is_active = 1", (product_id,))
    if not product or product[0]["status"] != "進行中":
        return RedirectResponse("/processes?error=product_locked", status_code=303)
    master = rows("SELECT * FROM process_masters WHERE id = ?", (process_master_id,))[0]
    name = master["name"]
    if not planned_minutes:
        planned_minutes = master["standard_minutes"] or 0
    target_hours = planned_minutes / 60 if planned_minutes else 0
    execute(
        """
        INSERT INTO processes(product_id, process_master_id, process_no, name, target_hours, planned_minutes, default_machine_id)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            product_id,
            process_master_id,
            process_no,
            name,
            target_hours,
            planned_minutes,
            int(default_machine_id) if default_machine_id else None,
        ),
    )
    return RedirectResponse("/processes", status_code=303)


def machine_is_used(machine_id: int):
    checks = [
        ("operation_records", "machine_id"),
        ("operation_events", "machine_id"),
        ("machine_schedules", "machine_id"),
        ("processes", "default_machine_id"),
    ]
    conn = get_db()
    try:
        for table, column in checks:
            if conn.execute(f"SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1", (machine_id,)).fetchone():
                return True
        return False
    finally:
        conn.close()


def process_master_is_used(process_master_id: int):
    conn = get_db()
    try:
        return bool(
            conn.execute(
                "SELECT 1 FROM processes WHERE process_master_id = ? LIMIT 1",
                (process_master_id,),
            ).fetchone()
        )
    finally:
        conn.close()


@app.get("/masters/machines", response_class=HTMLResponse)
def machine_master_page(request: Request, error: str = ""):
    machines = rows(
        """
        SELECT *,
               EXISTS(SELECT 1 FROM operation_records WHERE machine_id = machines.id)
               OR EXISTS(SELECT 1 FROM operation_events WHERE machine_id = machines.id)
               OR EXISTS(SELECT 1 FROM machine_schedules WHERE machine_id = machines.id)
               OR EXISTS(SELECT 1 FROM processes WHERE default_machine_id = machines.id)
               AS is_used
        FROM machines
        ORDER BY display_order, code
        """
    )
    return templates.TemplateResponse(
        "master_machines.html",
        {"request": request, "machines": machines, "error": error},
    )


@app.post("/masters/machines")
def add_machine_master(
    code: str = Form(...),
    name: str = Form(...),
    manufacturer: str = Form(""),
    model: str = Form(""),
    category: str = Form(""),
    hourly_rate: float = Form(0),
    display_order: int = Form(0),
    note: str = Form(""),
    is_active: str = Form("1"),
):
    if hourly_rate < 0 or display_order < 0:
        return RedirectResponse("/masters/machines?error=invalid_value", status_code=303)
    if rows("SELECT id FROM machines WHERE code = ? OR name = ?", (code, name)):
        return RedirectResponse("/masters/machines?error=duplicate", status_code=303)
    execute(
        """
        INSERT INTO machines(code, name, manufacturer, model, category, hourly_rate, display_order, note, is_active)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (code, name, manufacturer, model, category, hourly_rate, display_order, note, 1 if is_active else 0),
    )
    return RedirectResponse("/masters/machines", status_code=303)


@app.post("/masters/machines/{machine_id}")
def update_machine_master(
    machine_id: int,
    code: str = Form(...),
    name: str = Form(...),
    manufacturer: str = Form(""),
    model: str = Form(""),
    category: str = Form(""),
    hourly_rate: float = Form(0),
    display_order: int = Form(0),
    note: str = Form(""),
    is_active: str = Form("0"),
):
    if hourly_rate < 0 or display_order < 0:
        return RedirectResponse("/masters/machines?error=invalid_value", status_code=303)
    if rows("SELECT id FROM machines WHERE (code = ? OR name = ?) AND id <> ?", (code, name, machine_id)):
        return RedirectResponse("/masters/machines?error=duplicate", status_code=303)
    execute(
        """
        UPDATE machines
        SET code = ?, name = ?, manufacturer = ?, model = ?, category = ?,
            hourly_rate = ?, display_order = ?, note = ?, is_active = ?
        WHERE id = ?
        """,
        (
            code,
            name,
            manufacturer,
            model,
            category,
            hourly_rate,
            display_order,
            note,
            1 if is_active == "1" else 0,
            machine_id,
        ),
    )
    return RedirectResponse("/masters/machines", status_code=303)


@app.post("/masters/machines/{machine_id}/delete")
def delete_machine_master(machine_id: int):
    if machine_is_used(machine_id):
        execute("UPDATE machines SET is_active = 0 WHERE id = ?", (machine_id,))
    else:
        execute("DELETE FROM machines WHERE id = ?", (machine_id,))
    return RedirectResponse("/masters/machines", status_code=303)


@app.get("/masters/processes", response_class=HTMLResponse)
def process_master_page(request: Request, error: str = ""):
    process_masters = rows(
        """
        SELECT *,
               EXISTS(SELECT 1 FROM processes WHERE process_master_id = process_masters.id) AS is_used
        FROM process_masters
        ORDER BY display_order, name
        """
    )
    return templates.TemplateResponse(
        "master_processes.html",
        {"request": request, "process_masters": process_masters, "error": error},
    )


@app.post("/masters/processes")
def add_process_master(
    name: str = Form(...),
    category: str = Form(""),
    standard_minutes: int = Form(0),
    display_order: int = Form(0),
    note: str = Form(""),
    is_active: str = Form("1"),
):
    if standard_minutes < 0 or display_order < 0:
        return RedirectResponse("/masters/processes?error=invalid_value", status_code=303)
    if rows("SELECT id FROM process_masters WHERE name = ?", (name,)):
        return RedirectResponse("/masters/processes?error=duplicate", status_code=303)
    execute(
        """
        INSERT INTO process_masters(name, category, standard_minutes, display_order, note, is_active)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (name, category, standard_minutes, display_order, note, 1 if is_active else 0),
    )
    return RedirectResponse("/masters/processes", status_code=303)


@app.post("/masters/processes/{process_master_id}")
def update_process_master(
    process_master_id: int,
    name: str = Form(...),
    category: str = Form(""),
    standard_minutes: int = Form(0),
    display_order: int = Form(0),
    note: str = Form(""),
    is_active: str = Form("0"),
):
    if standard_minutes < 0 or display_order < 0:
        return RedirectResponse("/masters/processes?error=invalid_value", status_code=303)
    if rows("SELECT id FROM process_masters WHERE name = ? AND id <> ?", (name, process_master_id)):
        return RedirectResponse("/masters/processes?error=duplicate", status_code=303)
    execute(
        """
        UPDATE process_masters
        SET name = ?, category = ?, standard_minutes = ?, display_order = ?, note = ?, is_active = ?
        WHERE id = ?
        """,
        (name, category, standard_minutes, display_order, note, 1 if is_active == "1" else 0, process_master_id),
    )
    return RedirectResponse("/masters/processes", status_code=303)


@app.post("/masters/processes/{process_master_id}/delete")
def delete_process_master(process_master_id: int):
    if process_master_is_used(process_master_id):
        execute("UPDATE process_masters SET is_active = 0 WHERE id = ?", (process_master_id,))
    else:
        execute("DELETE FROM process_masters WHERE id = ?", (process_master_id,))
    return RedirectResponse("/masters/processes", status_code=303)


@app.get("/masters/process-machine-links", response_class=HTMLResponse)
def process_machine_link_page(request: Request, error: str = ""):
    if not can_manage_masters(request):
        return HTMLResponse("権限がありません。", status_code=403)
    return templates.TemplateResponse(
        "master_process_machine_links.html",
        {
            "request": request,
            "links": process_machine_link_rows(),
            "process_masters": rows("SELECT * FROM process_masters ORDER BY display_order, name"),
            "machines": rows("SELECT * FROM machines ORDER BY display_order, code"),
            "error": error,
        },
    )


@app.post("/masters/process-machine-links")
def add_process_machine_link(
    request: Request,
    process_id: int = Form(...),
    machine_id: int = Form(...),
    priority: int = Form(0),
    is_default: str = Form("0"),
    is_active: str = Form("1"),
    note: str = Form(""),
):
    if not can_manage_masters(request):
        return HTMLResponse("権限がありません。", status_code=403)
    result = upsert_process_machine_link(process_id, machine_id, max(0, priority), 1 if is_default == "1" else 0, 1 if is_active == "1" else 0, note.strip())
    if result == "missing":
        return RedirectResponse("/masters/process-machine-links?error=missing", status_code=303)
    return RedirectResponse("/masters/process-machine-links", status_code=303)


@app.post("/masters/process-machine-links/{link_id}")
def update_process_machine_link(
    request: Request,
    link_id: int,
    process_id: int = Form(...),
    machine_id: int = Form(...),
    priority: int = Form(0),
    is_default: str = Form("0"),
    is_active: str = Form("1"),
    note: str = Form(""),
):
    if not can_manage_masters(request):
        return HTMLResponse("権限がありません。", status_code=403)
    if rows("SELECT id FROM process_machine_links WHERE process_id = ? AND machine_id = ? AND id <> ?", (process_id, machine_id, link_id)):
        return RedirectResponse("/masters/process-machine-links?error=duplicate", status_code=303)
    execute(
        """
        UPDATE process_machine_links
        SET process_id = ?, machine_id = ?, priority = ?, is_default = ?, is_active = ?,
            note = ?, updated_at = datetime('now', 'localtime')
        WHERE id = ?
        """,
        (process_id, machine_id, max(0, priority), 1 if is_default == "1" else 0, 1 if is_active == "1" else 0, note.strip(), link_id),
    )
    return RedirectResponse("/masters/process-machine-links", status_code=303)


@app.post("/masters/process-machine-links/{link_id}/delete")
def delete_process_machine_link(request: Request, link_id: int):
    if not can_manage_masters(request):
        return HTMLResponse("権限がありません。", status_code=403)
    execute("UPDATE process_machine_links SET is_active = 0, updated_at = datetime('now', 'localtime') WHERE id = ?", (link_id,))
    return RedirectResponse("/masters/process-machine-links", status_code=303)


@app.get("/api/process-machine-links")
def process_machine_links_api(request: Request):
    if not can_manage_masters(request):
        return HTMLResponse("権限がありません。", status_code=403)
    return {"links": [dict(row) for row in process_machine_link_rows()]}


@app.post("/api/process-machine-links")
async def create_process_machine_link_api(request: Request):
    if not can_manage_masters(request):
        return HTMLResponse("権限がありません。", status_code=403)
    payload = await request.json()
    result = upsert_process_machine_link(
        int(payload.get("process_id")),
        int(payload.get("machine_id")),
        max(0, int(payload.get("priority") or 0)),
        1 if payload.get("is_default") else 0,
        1 if payload.get("is_active", True) else 0,
        (payload.get("note") or "").strip(),
    )
    if result == "missing":
        return JSONResponse({"ok": False, "message": "工程または機械が見つかりません。"}, status_code=404)
    return {"ok": True, "id": result}


@app.put("/api/process-machine-links/{link_id}")
async def update_process_machine_link_api(request: Request, link_id: int):
    if not can_manage_masters(request):
        return HTMLResponse("権限がありません。", status_code=403)
    payload = await request.json()
    process_id = int(payload.get("process_id"))
    machine_id = int(payload.get("machine_id"))
    if rows("SELECT id FROM process_machine_links WHERE process_id = ? AND machine_id = ? AND id <> ?", (process_id, machine_id, link_id)):
        return JSONResponse({"ok": False, "message": "同じ工程と機械の対応が既に登録されています。"}, status_code=409)
    execute(
        """
        UPDATE process_machine_links
        SET process_id = ?, machine_id = ?, priority = ?, is_default = ?, is_active = ?,
            note = ?, updated_at = datetime('now', 'localtime')
        WHERE id = ?
        """,
        (
            process_id,
            machine_id,
            max(0, int(payload.get("priority") or 0)),
            1 if payload.get("is_default") else 0,
            1 if payload.get("is_active", True) else 0,
            (payload.get("note") or "").strip(),
            link_id,
        ),
    )
    return {"ok": True}


@app.delete("/api/process-machine-links/{link_id}")
def delete_process_machine_link_api(request: Request, link_id: int):
    if not can_manage_masters(request):
        return HTMLResponse("権限がありません。", status_code=403)
    execute("UPDATE process_machine_links SET is_active = 0, updated_at = datetime('now', 'localtime') WHERE id = ?", (link_id,))
    return {"ok": True}


def process_operator_link_rows(active_only: bool = False):
    where = "WHERE pol.is_active = 1" if active_only else ""
    return rows(
        f"""
        SELECT pol.*, pm.name AS process_name, pm.display_order AS process_order,
               u.login_id, u.display_name, u.username,
               o.code AS operator_code, o.name AS operator_name
        FROM process_operator_links pol
        JOIN process_masters pm ON pm.id = pol.process_master_id
        JOIN users u ON u.id = pol.user_id
        LEFT JOIN operators o ON o.id = u.operator_id
        {where}
        ORDER BY pm.display_order, pm.name, COALESCE(o.code, ''), COALESCE(u.display_name, u.username), pol.id
        """
    )


def upsert_process_operator_link(process_master_id: int, user_id: int, is_active: int, note: str):
    process = rows("SELECT id FROM process_masters WHERE id = ?", (process_master_id,))
    user = rows(
        """
        SELECT id
        FROM users
        WHERE id = ?
          AND is_active = 1
          AND COALESCE(is_operator, 0) = 1
          AND operator_id IS NOT NULL
        """,
        (user_id,),
    )
    if not process or not user:
        return "missing"
    existing = rows(
        "SELECT id FROM process_operator_links WHERE process_master_id = ? AND user_id = ?",
        (process_master_id, user_id),
    )
    if existing:
        execute(
            """
            UPDATE process_operator_links
            SET is_active = ?, note = ?, updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (is_active, note, existing[0]["id"]),
        )
        return existing[0]["id"]
    execute(
        """
        INSERT INTO process_operator_links(process_master_id, user_id, is_active, note)
        VALUES (?, ?, ?, ?)
        """,
        (process_master_id, user_id, is_active, note),
    )
    return "created"


@app.get("/masters/process-operator-links", response_class=HTMLResponse)
def process_operator_link_page(request: Request, error: str = ""):
    if not can_manage_masters(request):
        return HTMLResponse("permission denied", status_code=403)
    return templates.TemplateResponse(
        "master_process_operator_links.html",
        {
            "request": request,
            "links": process_operator_link_rows(),
            "process_masters": rows("SELECT * FROM process_masters ORDER BY display_order, name"),
            "work_users": active_operator_candidates(),
            "error": error,
        },
    )


@app.post("/masters/process-operator-links")
def add_process_operator_link(
    request: Request,
    process_master_id: int = Form(...),
    user_id: int = Form(...),
    is_active: str = Form("1"),
    note: str = Form(""),
):
    if not can_manage_masters(request):
        return HTMLResponse("permission denied", status_code=403)
    result = upsert_process_operator_link(process_master_id, user_id, 1 if is_active == "1" else 0, note.strip())
    if result == "missing":
        return RedirectResponse("/masters/process-operator-links?error=missing", status_code=303)
    return RedirectResponse("/masters/process-operator-links", status_code=303)


@app.post("/masters/process-operator-links/{link_id}")
def update_process_operator_link(
    request: Request,
    link_id: int,
    process_master_id: int = Form(...),
    user_id: int = Form(...),
    is_active: str = Form("1"),
    note: str = Form(""),
):
    if not can_manage_masters(request):
        return HTMLResponse("permission denied", status_code=403)
    if rows(
        "SELECT id FROM process_operator_links WHERE process_master_id = ? AND user_id = ? AND id <> ?",
        (process_master_id, user_id, link_id),
    ):
        return RedirectResponse("/masters/process-operator-links?error=duplicate", status_code=303)
    execute(
        """
        UPDATE process_operator_links
        SET process_master_id = ?, user_id = ?, is_active = ?, note = ?, updated_at = datetime('now', 'localtime')
        WHERE id = ?
        """,
        (process_master_id, user_id, 1 if is_active == "1" else 0, note.strip(), link_id),
    )
    return RedirectResponse("/masters/process-operator-links", status_code=303)


@app.post("/masters/process-operator-links/{link_id}/delete")
def delete_process_operator_link(request: Request, link_id: int):
    if not can_manage_masters(request):
        return HTMLResponse("permission denied", status_code=403)
    execute("UPDATE process_operator_links SET is_active = 0, updated_at = datetime('now', 'localtime') WHERE id = ?", (link_id,))
    return RedirectResponse("/masters/process-operator-links", status_code=303)


@app.get("/api/processes/{process_id}/operators")
def process_operator_candidates_api(process_id: int):
    conn = get_db()
    try:
        process_master_id = process_master_id_for_process(conn, process_id)
        link_count = active_operator_link_count(conn, process_master_id)
    finally:
        conn.close()
    operators = []
    for item in schedule_operator_candidates():
        linked_ids = {part for part in str(item.get("linked_process_master_ids") or "").split(",") if part}
        if link_count and str(process_master_id) not in linked_ids:
            continue
        operators.append(item)
    return {"operators": operators}


@app.get("/summary", response_class=HTMLResponse)
def summary_page(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = ""):
    context = summary_context(start_date, end_date, product_no, product_name)
    return templates.TemplateResponse(
        "summary.html",
        {
            "request": request,
            **context,
        },
    )


@app.get("/summary/details", response_class=HTMLResponse)
def summary_details_page(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = ""):
    context = summary_context(start_date, end_date, product_no, product_name)
    return templates.TemplateResponse(
        "summary_details.html",
        {"request": request, "title": "実績一覧", "records": context["records"], **context},
    )


@app.get("/summary/by-machine", response_class=HTMLResponse)
def summary_by_machine_page(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = ""):
    context = summary_context(start_date, end_date, product_no, product_name)
    return templates.TemplateResponse(
        "summary_group.html",
        {"request": request, "title": "機械別集計", "items": context["by_machine"], "csv_url": f"/summary/by-machine.csv?{context['query']}", **context},
    )


@app.get("/summary/by-worker", response_class=HTMLResponse)
def summary_by_worker_page(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = ""):
    context = summary_context(start_date, end_date, product_no, product_name)
    return templates.TemplateResponse(
        "summary_group.html",
        {"request": request, "title": "作業者別集計", "items": context["by_operator"], "csv_url": f"/summary/by-worker.csv?{context['query']}", **context},
    )


def summary_group_csv(items, filename: str, title: str, context: dict):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([title])
    writer.writerow(["期間", context["start_date"], context["end_date"]])
    writer.writerow(["検索条件", "工番", context["product_no"], "品名", context["product_name"]])
    writer.writerow(["名称", "段取り分", "加工分", "停止＋中断分", "実績合計分", "目標分", "差異分"])
    for item in items:
        writer.writerow([item["name"], item["setup"], item["run"], item.get("stop_pause", item.get("alarm", 0)), item["actual"], item["target"], item["diff"]])
    return csv_response(output, filename)


@app.get("/summary/by-machine.csv")
def summary_by_machine_csv(start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = ""):
    context = summary_context(start_date, end_date, product_no, product_name)
    return summary_group_csv(context["by_machine"], "summary_by_machine.csv", "機械別集計", context)


@app.get("/summary/by-worker.csv")
def summary_by_worker_csv(start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = ""):
    context = summary_context(start_date, end_date, product_no, product_name)
    return summary_group_csv(context["by_operator"], "summary_by_worker.csv", "作業者別集計", context)


@app.get("/reports/machines", response_class=HTMLResponse)
def machine_report_page(
    request: Request,
    period: str = "daily",
    target_date: str | None = None,
    planned_minutes_per_day: int = 480,
):
    report = machine_utilization_report(
        period,
        parse_date(target_date),
        planned_minutes_per_day,
    )
    return templates.TemplateResponse(
        "machine_report.html",
        {"request": request, "report": report},
    )


@app.get("/schedules", response_class=HTMLResponse)
def schedule_page(
    request: Request,
    view: str = "week",
    target_date: str | None = None,
    start_hour: int = 8,
    machine_group: str = "all",
    product_id: str = "",
    process_id: str = "",
    error: str = "",
):
    schedule = machine_schedule_data(view, parse_date(target_date), machine_group, start_hour, product_id, process_id)
    return templates.TemplateResponse(
        "schedules.html",
        {"request": request, "schedule": schedule, "error": error, "readonly": current_user(request)["role"] == "worker"},
    )


@app.get("/api/products/{product_id}/processes")
def product_processes_api(product_id: int):
    process_rows = rows(
        """
        SELECT pr.id AS process_id,
               pr.product_id,
               p.customer,
               p.product_no AS job_no,
               p.name AS product_name,
               pr.process_no,
               pr.name AS process_name,
               pr.current_status AS status,
               pr.planned_minutes,
               pr.default_machine_id AS assigned_machine_id,
               pr.default_machine_id AS machine_id
        FROM processes pr
        JOIN products p ON p.id = pr.product_id
        LEFT JOIN process_masters pm ON pm.id = pr.process_master_id
        WHERE pr.product_id = ?
          AND p.is_active = 1
          AND COALESCE(pm.is_active, 1) = 1
        ORDER BY COALESCE(pr.process_no, pm.display_order), pr.process_no, pr.id
        """,
        (product_id,),
    )
    return {"processes": [dict(row) for row in process_rows]}


@app.get("/api/processes/{process_id}/machines")
def process_machines_api(process_id: int, include_machine_id: int | None = None):
    machine_rows = process_machine_rows(process_id, include_machine_id)
    return {
        "machines": [
            {
                "id": row["machine_id"],
                "machine_id": row["machine_id"],
                "machine_code": row["machine_code"],
                "machine_name": row["machine_name"],
                "priority": row["priority"] if row["priority"] is not None else 9999,
                "is_default": bool(row["is_default"]),
                "is_linked": bool(row["is_linked"]),
            }
            for row in machine_rows
        ]
    }


@app.get("/gantt/by-job", response_class=HTMLResponse)
def job_gantt_alias():
    return RedirectResponse("/gantt/jobs", status_code=303)


@app.get("/gantt/products", response_class=HTMLResponse)
@app.get("/gantt/by-product", response_class=HTMLResponse)
def product_gantt_alias(request: Request):
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(f"/gantt/jobs{query}", status_code=303)


@app.get("/gantt/jobs", response_class=HTMLResponse)
def job_gantt_page(
    request: Request,
    view: str = "week",
    target_date: str | None = None,
    start_hour: int = 8,
    customer: str = "",
    product_no: str = "",
    product_name: str = "",
    process_name: str = "",
    machine_id: str = "",
    status: str = "",
    due_date: str = "",
):
    search = {
        "customer": customer.strip(),
        "product_no": product_no.strip(),
        "product_name": product_name.strip(),
        "process_name": process_name.strip(),
        "machine_id": machine_id.strip(),
        "status": status.strip(),
        "due_date": due_date.strip(),
    }
    gantt = job_gantt_data_v2(view, parse_date(target_date), search, start_hour)
    return templates.TemplateResponse(
        "gantt_jobs.html",
        {"request": request, "gantt": gantt, "readonly": current_user(request)["role"] == "worker"},
    )


@app.post("/schedules")
def add_schedule(
    product_id: int = Form(...),
    process_id: int = Form(...),
    machine_id: int = Form(...),
    operator_id: str = Form(""),
    planned_start_at: str = Form(...),
    planned_end_at: str = Form(...),
    note: str = Form(""),
):
    start_at = parse_datetime_local(planned_start_at)
    end_at = parse_datetime_local(planned_end_at)
    if end_at <= start_at:
        return RedirectResponse("/schedules?error=invalid_time", status_code=303)
    product = rows(
        """
        SELECT p.status, pr.process_no, pr.name
        FROM products p
        JOIN processes pr ON pr.product_id = p.id
        WHERE p.id = ? AND pr.id = ? AND p.is_active = 1
        """,
        (product_id, process_id),
    )
    if not product:
        return RedirectResponse("/schedules?error=process_mismatch", status_code=303)
    if product[0]["status"] != "進行中":
        return RedirectResponse("/schedules?error=product_locked", status_code=303)
    machine_error = schedule_machine_error(process_id, machine_id)
    if machine_error:
        return RedirectResponse(f"/schedules?error={machine_error}", status_code=303)
    if operator_id and not schedule_operator_allowed_for_process(operator_id, process_id):
        return RedirectResponse("/schedules?error=operator_mismatch", status_code=303)
    if schedule_overlap_exists(machine_id, start_at, end_at):
        return RedirectResponse("/schedules?error=overlap", status_code=303)
    execute(
        """
        INSERT INTO machine_schedules(
            product_id, process_id, machine_id, operator_id,
            planned_start_at, planned_end_at, note, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 'not_started')
        """,
        (
            product_id,
            process_id,
            machine_id,
            int(operator_id) if operator_id else None,
            start_at.strftime("%Y-%m-%d %H:%M:%S"),
            end_at.strftime("%Y-%m-%d %H:%M:%S"),
            note,
        ),
    )
    return RedirectResponse(f"/schedules?view=week&target_date={start_at.date()}", status_code=303)


@app.get("/schedules/{schedule_id}/edit", response_class=HTMLResponse)
def edit_schedule_page(request: Request, schedule_id: int):
    schedule_rows = rows(
        """
        SELECT s.*, p.product_no, p.name AS product_name, p.status AS product_status,
               pr.name AS process_name, pr.process_no, pr.process_master_id,
               m.code AS machine_code, m.name AS machine_name,
               o.name AS operator_name
        FROM machine_schedules s
        JOIN products p ON p.id = s.product_id
        JOIN processes pr ON pr.id = s.process_id
        JOIN machines m ON m.id = s.machine_id
        LEFT JOIN operators o ON o.id = s.operator_id
        WHERE s.id = ?
        """,
        (schedule_id,),
    )
    if not schedule_rows:
        raise HTTPException(status_code=404, detail="Schedule not found")
    schedule = dict(schedule_rows[0])
    schedule["planned_start_value"] = datetime_local_value(schedule["planned_start_at"])
    schedule["planned_end_value"] = datetime_local_value(schedule["planned_end_at"])
    options = schedule_options()
    options["operators"] = schedule_operator_candidates(schedule["operator_id"])
    return templates.TemplateResponse(
        "schedule_edit.html",
        {"request": request, "schedule": schedule, "locked": schedule["product_status"] in ("完了", "キャンセル"), **options},
    )


@app.post("/schedules/{schedule_id}/edit")
def update_schedule(
    schedule_id: int,
    machine_id: int = Form(...),
    operator_id: str = Form(""),
    planned_start_at: str = Form(...),
    planned_end_at: str = Form(...),
    note: str = Form(""),
    status: str = Form("not_started"),
):
    start_at = parse_datetime_local(planned_start_at)
    end_at = parse_datetime_local(planned_end_at)
    if end_at <= start_at:
        return RedirectResponse(f"/schedules/{schedule_id}/edit?error=invalid_time", status_code=303)
    product = rows(
        """
        SELECT p.status
        FROM machine_schedules s
        JOIN products p ON p.id = s.product_id
        WHERE s.id = ?
        """,
        (schedule_id,),
    )
    if product and product[0]["status"] in ("完了", "キャンセル"):
        return RedirectResponse(f"/schedules/{schedule_id}/edit?error=product_locked", status_code=303)
    process = rows(
        """
        SELECT pr.id
        FROM machine_schedules s
        JOIN processes pr ON pr.id = s.process_id
        WHERE s.id = ?
        """,
        (schedule_id,),
    )
    if not process:
        raise HTTPException(status_code=404, detail="Schedule not found")
    current_schedule = rows("SELECT machine_id, operator_id FROM machine_schedules WHERE id = ?", (schedule_id,))
    current_machine_id = current_schedule[0]["machine_id"] if current_schedule else None
    current_operator_id = current_schedule[0]["operator_id"] if current_schedule else None
    machine_error = schedule_machine_error(process[0]["id"], machine_id, current_machine_id)
    if machine_error:
        return RedirectResponse(f"/schedules/{schedule_id}/edit?error={machine_error}", status_code=303)
    if operator_id and str(operator_id) != str(current_operator_id or "") and not schedule_operator_allowed_for_process(operator_id, process[0]["id"]):
        return RedirectResponse(f"/schedules/{schedule_id}/edit?error=operator_mismatch", status_code=303)
    if schedule_overlap_exists(machine_id, start_at, end_at, exclude_id=schedule_id):
        return RedirectResponse(f"/schedules/{schedule_id}/edit?error=overlap", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        schedule = conn.execute(
            "SELECT * FROM machine_schedules WHERE id = ?",
            (schedule_id,),
        ).fetchone()
        if not schedule:
            conn.rollback()
            raise HTTPException(status_code=404, detail="Schedule not found")
        before = schedule_snapshot(schedule)
        conn.execute(
            """
            UPDATE machine_schedules
            SET machine_id = ?, operator_id = ?, planned_start_at = ?,
                planned_end_at = ?, note = ?, status = ?,
                updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (
                machine_id,
                int(operator_id) if operator_id else None,
                start_at.strftime("%Y-%m-%d %H:%M:%S"),
                end_at.strftime("%Y-%m-%d %H:%M:%S"),
                note,
                status,
                schedule_id,
            ),
        )
        updated = conn.execute(
            "SELECT * FROM machine_schedules WHERE id = ?",
            (schedule_id,),
        ).fetchone()
        after = schedule_snapshot(updated)
        log_schedule_change(conn, schedule_id, before, after)
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(f"/schedules?view=week&target_date={start_at.date()}", status_code=303)


@app.post("/api/schedules/{schedule_id}/move")
async def move_schedule_api(schedule_id: int, request: Request):
    payload = await request.json()
    machine_id = int(payload.get("machine_id"))
    new_start_at = snap_to_30_minutes(parse_datetime_local(payload.get("planned_start_at", "")))
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        schedule = conn.execute(
            """
            SELECT s.*, p.status AS product_status, pr.process_no, pr.name AS process_name
            FROM machine_schedules s
            JOIN products p ON p.id = s.product_id
            JOIN processes pr ON pr.id = s.process_id
            WHERE s.id = ?
            """,
            (schedule_id,),
        ).fetchone()
        if not schedule:
            conn.rollback()
            return JSONResponse({"ok": False, "message": "予定が見つかりません。"}, status_code=404)
        if schedule["product_status"] in ("完了", "キャンセル"):
            conn.rollback()
            return JSONResponse({"ok": False, "message": "完了またはキャンセル済みの工番は編集できません。"}, status_code=409)
        machine_error = schedule_machine_error(schedule["process_id"], machine_id, schedule["machine_id"])
        if machine_error:
            conn.rollback()
            message = "この工程は機械別ガントの登録対象外です。外注加工は外注管理で登録してください。" if machine_error == "process_not_schedulable" else "選択した工程に対応していない機械です。"
            return JSONResponse({"ok": False, "message": message}, status_code=409)
        old_start = datetime.fromisoformat(schedule["planned_start_at"])
        old_end = datetime.fromisoformat(schedule["planned_end_at"])
        duration = old_end - old_start
        new_end_at = new_start_at + duration
        if schedule_overlap_exists(machine_id, new_start_at, new_end_at, exclude_id=schedule_id):
            conn.rollback()
            return JSONResponse(
                {"ok": False, "message": "同じ機械で同じ時間帯に予定が重複しています。"},
                status_code=409,
            )
        before = schedule_snapshot(schedule)
        conn.execute(
            """
            UPDATE machine_schedules
            SET machine_id = ?, planned_start_at = ?, planned_end_at = ?,
                updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (
                machine_id,
                new_start_at.strftime("%Y-%m-%d %H:%M:%S"),
                new_end_at.strftime("%Y-%m-%d %H:%M:%S"),
                schedule_id,
            ),
        )
        updated = conn.execute(
            "SELECT * FROM machine_schedules WHERE id = ?",
            (schedule_id,),
        ).fetchone()
        after = schedule_snapshot(updated)
        log_schedule_change(conn, schedule_id, before, after)
        conn.commit()
        return {
            "ok": True,
            "schedule_id": schedule_id,
            "planned_start_at": after["planned_start_at"],
            "planned_end_at": after["planned_end_at"],
            "duration_minutes": int(duration.total_seconds() / 60),
        }
    finally:
        conn.close()


@app.post("/api/schedules/{schedule_id}/status")
async def update_schedule_status_api(schedule_id: int, request: Request):
    payload = await request.json()
    status = payload.get("status")
    if status not in PROCESS_STATUS_LABELS:
        return JSONResponse({"ok": False, "message": "ステータスが不正です。"}, status_code=400)
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        schedule = conn.execute(
            """
            SELECT s.*, p.status AS product_status
            FROM machine_schedules s
            JOIN products p ON p.id = s.product_id
            WHERE s.id = ?
            """,
            (schedule_id,),
        ).fetchone()
        if not schedule:
            conn.rollback()
            return JSONResponse({"ok": False, "message": "予定が見つかりません。"}, status_code=404)
        if schedule["product_status"] in ("完了", "キャンセル"):
            conn.rollback()
            return JSONResponse({"ok": False, "message": "完了またはキャンセル済みの工番は編集できません。"}, status_code=409)
        before = schedule_snapshot(schedule)
        conn.execute(
            """
            UPDATE machine_schedules
            SET status = ?, updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (status, schedule_id),
        )
        updated = conn.execute(
            "SELECT * FROM machine_schedules WHERE id = ?",
            (schedule_id,),
        ).fetchone()
        after = schedule_snapshot(updated)
        log_schedule_change(conn, schedule_id, before, after)
        conn.commit()
        return {"ok": True, "status": status, "status_label": process_status_label(status)}
    finally:
        conn.close()


@app.get("/summary.csv")
def summary_csv(start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = ""):
    context = summary_context(start_date, end_date, product_no, product_name)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["期間", context["start_date"], context["end_date"]])
    writer.writerow(["検索条件", "工番", context["product_no"], "品名", context["product_name"]])
    writer.writerow(["区分", "客先", "工番", "品名", "工程別段取り時間", "工程別加工時間", "停止＋中断分", "実績合計分", "目標分", "差異分"])
    for label, rows_to_write in (("品名別", context["by_product_name"]), ("工番別", context["by_product"])):
        for item in rows_to_write:
            setup_text = " / ".join([f"{line['process']}: {line['setup']}分" for line in item["process_breakdown"] if line["setup"]]) or "0分"
            run_text = " / ".join([f"{line['process']}: {line['run']}分" for line in item["process_breakdown"] if line["run"]]) or "0分"
            writer.writerow(
                [
                    label,
                    item["customer"],
                    item["product_no"],
                    item["product_name"],
                    setup_text,
                    run_text,
                    item["stop_pause"],
                    item["actual"],
                    item["target"],
                    item["diff"],
                ]
            )
    writer.writerow([])
    writer.writerow(["区分", "名称", "段取り分", "加工分", "実績合計分", "目標分", "差異分"])
    for item in context["by_process"]:
        writer.writerow(
            [
                "工程別",
                item["name"],
                item["setup"],
                item["run"],
                item["actual"],
                item["target"],
                item["diff"],
            ]
        )
    return csv_response(output, "operation_summary.csv")


# Barcode / smartphone MES extension. These routes coexist with the original
# desktop screens and keep operation_records available for legacy reporting.
def qr_png(value: str):
    try:
        import qrcode
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="QRコード機能のライブラリが未導入です。") from exc
    image = qrcode.make(value)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return Response(buffer.getvalue(), media_type="image/png")


@app.get("/qr/products/{product_id}.png")
def product_qr_image(product_id: int):
    product = rows("SELECT qr_code_value FROM products WHERE id = ?", (product_id,))
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return qr_png(product[0]["qr_code_value"] or f"PRODUCT:{product_id}")


@app.get("/qr/machines/{machine_id}.png")
def machine_qr_image(request: Request, machine_id: int):
    if not can_print_machine_qr(request):
        raise HTTPException(status_code=403, detail="機械QRコードを表示する権限がありません。")
    machine = ensure_machine_qr_value(machine_id)
    if not machine:
        raise HTTPException(status_code=404, detail="Machine not found")
    return qr_png(machine["qr_code_value"])


@app.get("/products/{product_id}/qr", response_class=HTMLResponse)
def product_qr_page(request: Request, product_id: int):
    product = rows("SELECT * FROM products WHERE id = ?", (product_id,))
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return templates.TemplateResponse("product_qr.html", {"request": request, "product": product[0]})


@app.post("/products/{product_id}/template")
def apply_process_template(product_id: int, request: Request, template_id: int = Form(...)):
    user = current_user(request)
    if not user_can(user, "office", "manager", "admin", "president"):
        return RedirectResponse(f"/products/{product_id}?error=permission", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        steps = conn.execute("SELECT * FROM process_template_steps WHERE template_id = ? ORDER BY step_order", (template_id,)).fetchall()
        if not product or not steps or product["status"] in ("完了", "キャンセル"):
            conn.rollback()
            return RedirectResponse(f"/products/{product_id}?error=template", status_code=303)
        existing_ids = [row["id"] for row in conn.execute("SELECT id FROM processes WHERE product_id = ?", (product_id,)).fetchall()]
        if existing_ids:
            placeholders = ",".join("?" for _ in existing_ids)
            used = conn.execute(f"SELECT 1 FROM operation_logs WHERE process_id IN ({placeholders}) UNION SELECT 1 FROM operation_records WHERE process_id IN ({placeholders}) LIMIT 1", tuple(existing_ids) * 2).fetchone()
            if used:
                conn.rollback()
                return RedirectResponse(f"/products/{product_id}?error=process_history", status_code=303)
        before = [dict(row) for row in conn.execute("SELECT * FROM processes WHERE product_id = ?", (product_id,)).fetchall()]
        conn.execute("DELETE FROM processes WHERE product_id = ?", (product_id,))
        for step in steps:
            conn.execute("""INSERT INTO processes(product_id, process_no, name, target_hours, planned_minutes,
                         default_machine_id, planned_machine_id, process_type, setup_required, current_status,
                         progress_status, note, created_at, updated_at)
                         VALUES (?, ?, ?, 0, 0, ?, ?, ?, ?, 'not_started', 'not_started', ?,
                                 datetime('now','localtime'), datetime('now','localtime'))""",
                         (product_id, step["step_order"], step["process_name"], step["default_machine_id"],
                          step["default_machine_id"], step["process_type"], step["setup_required"], step["note"]))
        after = [dict(row) for row in conn.execute("SELECT * FROM processes WHERE product_id = ?", (product_id,)).fetchall()]
        write_audit(conn, user, "process_template_apply", "products", product_id, before, after)
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(f"/products/{product_id}", status_code=303)


@app.get("/masters/templates", response_class=HTMLResponse)
def templates_page(request: Request):
    template_rows = rows("""SELECT t.*, COUNT(s.id) AS step_count FROM process_templates t
                         LEFT JOIN process_template_steps s ON s.template_id = t.id
                         GROUP BY t.id ORDER BY t.is_active DESC, t.name""")
    step_rows = rows("""SELECT s.*, m.code AS machine_code, m.name AS machine_name
                        FROM process_template_steps s LEFT JOIN machines m ON m.id = s.default_machine_id
                        ORDER BY s.template_id, s.step_order""")
    steps_by_template = {}
    for step in step_rows:
        steps_by_template.setdefault(step["template_id"], []).append(step)
    return templates.TemplateResponse("master_templates.html", {"request": request, "template_rows": template_rows,
        "steps_by_template": steps_by_template, "machines": rows("SELECT * FROM machines WHERE is_active = 1 ORDER BY display_order, code")})


@app.post("/masters/templates")
def add_template(request: Request, name: str = Form(...), has_outsource: str = Form("0"), note: str = Form("")):
    user = current_user(request)
    if not user_can(user, "admin"):
        return RedirectResponse("/masters/templates?error=permission", status_code=303)
    conn = get_db()
    try:
        conn.execute("INSERT INTO process_templates(name, has_outsource, note) VALUES (?, ?, ?)", (name.strip(), int(has_outsource == "1"), note.strip()))
        template_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        write_audit(conn, user, "master_create", "process_templates", template_id, after={"name": name})
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        return RedirectResponse("/masters/templates?error=duplicate", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/templates", status_code=303)


@app.post("/masters/templates/{template_id}/steps")
def add_template_step(template_id: int, request: Request, step_order: int = Form(...), process_name: str = Form(...),
                      process_type: str = Form("internal"), setup_required: str = Form("0"), default_machine_id: str = Form(""),
                      default_days: int = Form(0), note: str = Form("")):
    user = current_user(request)
    if not user_can(user, "admin"):
        return RedirectResponse("/masters/templates?error=permission", status_code=303)
    conn = get_db()
    try:
        conn.execute("""INSERT INTO process_template_steps(template_id, step_order, process_name, process_type,
                     setup_required, default_machine_id, default_days, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                     (template_id, step_order, process_name.strip(), process_type, int(setup_required == "1"),
                      int(default_machine_id) if default_machine_id else None, default_days, note.strip()))
        write_audit(conn, user, "master_create", "process_template_steps", template_id, after={"process_name": process_name})
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        return RedirectResponse("/masters/templates?error=step", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/templates", status_code=303)


def mobile_context(product_id: int, machine_id: int, process_id: int | None = None):
    product_rows = rows("SELECT * FROM products WHERE id = ? AND is_active = 1", (product_id,))
    machine_rows = rows("SELECT * FROM machines WHERE id = ? AND is_active = 1", (machine_id,))
    if not product_rows or not machine_rows:
        raise HTTPException(status_code=404, detail="工番または機械が見つかりません。")
    product = product_rows[0]
    if process_id:
        process_rows = rows(
            "SELECT * FROM processes WHERE id = ? AND product_id = ?",
            (process_id, product_id),
        )
        if not process_rows:
            raise HTTPException(status_code=400, detail="選択した工程がこの品名に紐づいていません。")
    else:
        process_rows = rows(
            """SELECT * FROM processes WHERE product_id = ?
               AND current_status NOT IN ('finished', 'shipped')
               ORDER BY process_no LIMIT 1""", (product_id,))
    if not process_rows:
        process_rows = rows(
            "SELECT * FROM processes WHERE product_id = ? ORDER BY process_no DESC LIMIT 1",
            (product_id,),
        )
    return dict(product), dict(machine_rows[0]), (dict(process_rows[0]) if process_rows else None)


def allowed_events(process):
    if not process:
        return []
    status = process["current_status"] or "not_started"
    process_type = process["process_type"] or process_type_for_name(process["name"])
    if process_type == "inspection":
        return [("inspection_finish", "検査完了")] if status != "finished" else []
    if process_type == "packing":
        return [("packing_finish", "梱包完了")] if status != "finished" else []
    if process_type in ("outsource", "shipping"):
        return []
    return {
        "not_started": [("setup_start", "段取り開始"), ("process_start", "加工開始")],
        "setup_running": [("setup_finish", "段取り完了"), ("pause", "中断"), ("stop_start", "停止")],
        "setup_finished": [("process_start", "加工開始")],
        "processing": [("process_finish", "加工完了"), ("pause", "中断"), ("stop_start", "停止")],
        "paused": [("resume", "再開")],
        "stopped": [("stop_resume", "停止後再開")],
    }.get(status, [])


@app.get("/mobile", response_class=HTMLResponse)
def mobile_page(request: Request):
    return templates.TemplateResponse("mobile_menu.html", {"request": request, "user": current_user(request)})


@app.post("/mobile/login")
def mobile_login():
    return RedirectResponse("/login", status_code=303)


@app.post("/mobile/logout")
def mobile_logout():
    return RedirectResponse("/logout", status_code=303)


@app.get("/mobile/scan", response_class=HTMLResponse)
def mobile_scan_page(request: Request, product_id: str = "", process_id: str = "", machine_id: str = "", schedule_id: str = ""):
    user = current_user(request)
    if not user:
        return RedirectResponse("/mobile", status_code=303)
    if product_id and machine_id:
        suffix = f"&process_id={process_id}" if process_id else ""
        schedule_suffix = f"&schedule_id={schedule_id}" if schedule_id else ""
        return RedirectResponse(f"/mobile/operation?product_id={product_id}&machine_id={machine_id}{suffix}{schedule_suffix}", status_code=303)
    return templates.TemplateResponse("mobile_scan.html", {"request": request, "user": user,
        "products": rows("SELECT * FROM products WHERE is_active = 1 AND status IN ('進行中','保留') ORDER BY due_date, customer, product_no, name"),
        "machines": rows("SELECT * FROM machines WHERE is_active = 1 ORDER BY display_order, code")})


@app.post("/mobile/scan")
def mobile_scan_submit(request: Request, product_code: str = Form(""), machine_code: str = Form(""),
                       product_id: str = Form(""), machine_id: str = Form("")):
    if not current_user(request):
        return RedirectResponse("/mobile", status_code=303)
    if not product_id:
        code = product_code.strip()
        if code.upper().startswith("PRODUCT:"):
            code = code.split(":", 1)[1].strip()
            product = rows("SELECT id FROM products WHERE id = ? AND is_active = 1", (code,))
        else:
            product = rows("SELECT id FROM products WHERE qr_code_value = ? OR product_no = ? ORDER BY id", (code, code))
            if len(product) > 1:
                return RedirectResponse("/mobile/scan?error=multiple_products", status_code=303)
        product_id = str(product[0]["id"]) if product else ""
    if not machine_id:
        machine = rows("SELECT id FROM machines WHERE qr_code_value = ? OR code = ?", (machine_code.strip(), machine_code.strip()))
        machine_id = str(machine[0]["id"]) if machine else ""
    if not product_id or not machine_id:
        return RedirectResponse("/mobile/scan?error=not_found", status_code=303)
    return RedirectResponse(f"/mobile/operation?product_id={product_id}&machine_id={machine_id}", status_code=303)


@app.get("/mobile/operation", response_class=HTMLResponse)
def mobile_operation_page(request: Request, product_id: int, machine_id: int, process_id: int | None = None, schedule_id: int | None = None):
    user = current_user(request)
    if not user:
        return RedirectResponse("/mobile", status_code=303)
    product, machine, process = mobile_context(product_id, machine_id, process_id)
    schedule = None
    if schedule_id:
        schedule_rows = rows(
            """
            SELECT s.*, m.code AS machine_code, m.name AS machine_name
            FROM machine_schedules s
            JOIN machines m ON m.id = s.machine_id
            WHERE s.id = ? AND s.product_id = ? AND s.process_id = ? AND s.machine_id = ?
            """,
            (schedule_id, product_id, process["id"] if process else 0, machine_id),
        )
        schedule = dict(schedule_rows[0]) if schedule_rows else None
    stop_info = None
    if process and process.get("current_status") == "stopped":
        stop_rows = rows(
            """SELECT ol.*, sr.name AS stop_reason_name FROM operation_logs ol
               LEFT JOIN stop_reasons sr ON sr.id = ol.stop_reason_id
               WHERE ol.process_id = ? AND ol.event_type = 'stop_start'
               ORDER BY datetime(ol.event_time) DESC, ol.id DESC LIMIT 1""",
            (process["id"],),
        )
        if stop_rows:
            stop_info = dict(stop_rows[0])
            try:
                stop_info["elapsed_minutes"] = max(0, int((datetime.now() - datetime.fromisoformat(stop_info["event_time"])).total_seconds() // 60))
            except ValueError:
                stop_info["elapsed_minutes"] = 0
    return templates.TemplateResponse("mobile_operation.html", {"request": request, "user": user, "product": product,
        "machine": machine, "process": process, "events": allowed_events(process),
        "pause_reasons": rows("SELECT * FROM pause_reasons WHERE is_active = 1 ORDER BY id"),
        "stop_reasons": rows("SELECT * FROM stop_reasons WHERE is_active = 1 ORDER BY id"), "stop_info": stop_info,
        "schedule": schedule})


@app.post("/mobile/event")
def mobile_event(request: Request, product_id: int = Form(...), process_id: int = Form(...), machine_id: int = Form(...),
                 event_type: str = Form(...), pause_reason_id: str = Form(""), pause_reason_text: str = Form(""),
                 stop_reason_id: str = Form(""), stop_reason_text: str = Form(""),
                 good_qty: str = Form(""), defect_qty: str = Form(""), note: str = Form("")):
    user = current_user(request)
    if not user:
        return RedirectResponse("/mobile", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        process = conn.execute("SELECT * FROM processes WHERE id = ? AND product_id = ?", (process_id, product_id)).fetchone()
        product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if not process or not product or product["status"] in ("完了", "キャンセル"):
            conn.rollback()
            return RedirectResponse("/mobile/scan?error=locked", status_code=303)
        work_user = work_user_allowed_for_process(conn, user["id"], process_id)
        if not work_user:
            conn.rollback()
            return RedirectResponse(f"/mobile/operation?product_id={product_id}&machine_id={machine_id}&process_id={process_id}&error=operator_mismatch", status_code=303)
        allowed = {key for key, _ in allowed_events(dict(process))}
        if event_type not in allowed:
            conn.rollback()
            return RedirectResponse(f"/mobile/operation?product_id={product_id}&machine_id={machine_id}&error=transition", status_code=303)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        operator_id = work_user["operator_id"]
        if event_type in ("setup_start", "setup_finish") or process["current_status"] == "setup_running":
            work_phase = "setup"
        else:
            work_phase = "machining"
        conn.execute("""INSERT INTO operation_logs(product_id, process_id, operator_id, user_id, machine_id, event_type, work_phase, event_time,
                      pause_reason_id, pause_reason_text, stop_reason_id, stop_reason_text, good_qty, defect_qty, note)
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                      (product_id, process_id, operator_id, user["id"], machine_id, event_type, work_phase, now,
                       int(pause_reason_id) if pause_reason_id else None, pause_reason_text.strip() or None,
                       int(stop_reason_id) if stop_reason_id else None, stop_reason_text.strip() or None,
                       int(good_qty) if good_qty else None, int(defect_qty) if defect_qty else None, note.strip() or None))
        before = dict(process)
        current = process["current_status"]
        if event_type == "setup_start":
            new_status, paused_from = "setup_running", None
            active = conn.execute("SELECT id FROM operation_records WHERE machine_id = ? AND status = 'running'", (machine_id,)).fetchone()
            if active:
                conn.rollback()
                return RedirectResponse(f"/mobile/operation?product_id={product_id}&machine_id={machine_id}&process_id={process_id}&error=machine_busy", status_code=303)
            conn.execute("""INSERT INTO operation_records(machine_id, product_id, process_id, operator_id, user_id, work_phase, start_at, status, start_note)
                            VALUES (?, ?, ?, ?, ?, 'setup', ?, 'running', ?)""", (machine_id, product_id, process_id, operator_id or 1, user["id"], now, note.strip() or None))
        elif event_type == "setup_finish":
            new_status, paused_from = "setup_finished", None
            running = conn.execute("SELECT * FROM operation_records WHERE machine_id = ? AND process_id = ? AND status = 'running' AND work_phase='setup'", (machine_id, process_id)).fetchone()
            if running:
                duration = max(0, int((datetime.now() - datetime.fromisoformat(running["start_at"])).total_seconds() // 60))
                conn.execute("UPDATE operation_records SET end_at=?, duration_minutes=?, status='stopped', stop_note=?, updated_at=datetime('now','localtime') WHERE id=?", (now, duration, note.strip() or None, running["id"]))
        elif event_type == "process_start":
            new_status, paused_from = "processing", None
            active = conn.execute("SELECT id FROM operation_records WHERE machine_id = ? AND status = 'running'", (machine_id,)).fetchone()
            if active:
                conn.rollback()
                return RedirectResponse(f"/mobile/operation?product_id={product_id}&machine_id={machine_id}&error=machine_busy", status_code=303)
            conn.execute("""INSERT INTO operation_records(machine_id, product_id, process_id, operator_id, user_id, work_phase, start_at, status, start_note)
                            VALUES (?, ?, ?, ?, ?, 'machining', ?, 'running', ?)""", (machine_id, product_id, process_id, operator_id or 1, user["id"], now, note.strip() or None))
        elif event_type == "pause":
            new_status, paused_from = "paused", current
            running = conn.execute("SELECT * FROM operation_records WHERE machine_id = ? AND status = 'running'", (machine_id,)).fetchone()
            if running:
                duration = max(0, int((datetime.now() - datetime.fromisoformat(running["start_at"])).total_seconds() // 60))
                conn.execute("UPDATE operation_records SET end_at=?, duration_minutes=?, status='stopped', stop_note=?, updated_at=datetime('now','localtime') WHERE id=?", (now, duration, pause_reason_text.strip() or "中断", running["id"]))
        elif event_type == "resume": new_status, paused_from = process["paused_from_status"] or "processing", None
        elif event_type == "stop_start":
            new_status, paused_from = "stopped", None
            running = conn.execute("SELECT * FROM operation_records WHERE machine_id = ? AND status = 'running'", (machine_id,)).fetchone()
            if running:
                duration = max(0, int((datetime.now() - datetime.fromisoformat(running["start_at"])).total_seconds() // 60))
                conn.execute("UPDATE operation_records SET end_at=?, duration_minutes=?, status='stopped', stop_note=?, updated_at=datetime('now','localtime') WHERE id=?", (now, duration, stop_reason_text.strip() or "停止", running["id"]))
        elif event_type == "stop_resume": new_status, paused_from = process["stopped_from_status"] or "processing", None
        elif event_type in ("process_finish", "inspection_finish", "packing_finish"):
            new_status, paused_from = "finished", None
            running = conn.execute("SELECT * FROM operation_records WHERE machine_id = ? AND process_id = ? AND status = 'running'", (machine_id, process_id)).fetchone()
            if running:
                duration = max(0, int((datetime.now() - datetime.fromisoformat(running["start_at"])).total_seconds() // 60))
                conn.execute("UPDATE operation_records SET end_at=?, duration_minutes=?, status='stopped', stop_note=?, updated_at=datetime('now','localtime') WHERE id=?", (now, duration, note.strip() or None, running["id"]))
        else:
            conn.rollback(); return RedirectResponse("/mobile/scan", status_code=303)
        if event_type in ("resume", "stop_resume") and new_status == "processing":
            active = conn.execute("SELECT id FROM operation_records WHERE machine_id = ? AND status = 'running'", (machine_id,)).fetchone()
            if active:
                conn.rollback()
                return RedirectResponse(f"/mobile/operation?product_id={product_id}&machine_id={machine_id}&error=machine_busy", status_code=303)
            conn.execute("""INSERT INTO operation_records(machine_id, product_id, process_id, operator_id, user_id, work_phase, start_at, status, start_note)
                            VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?)""", (machine_id, product_id, process_id, operator_id or 1, user["id"], work_phase, now, "再開" if event_type == "resume" else "停止後再開"))
        conn.execute("""UPDATE processes SET current_status=?, paused_from_status=?, stopped_from_status=?, stop_reason_id=?, stop_reason_text=?, progress_status=?,
                      actual_start_time=COALESCE(actual_start_time, ?), actual_end_time=CASE WHEN ?='finished' THEN ? ELSE actual_end_time END,
                      started_at=COALESCE(started_at, ?), completed_at=CASE WHEN ?='finished' THEN ? ELSE completed_at END,
                      updated_at=datetime('now','localtime') WHERE id=?""",
                      (new_status, paused_from, current if event_type == "stop_start" else None,
                       int(stop_reason_id) if event_type == "stop_start" and stop_reason_id else None,
                       stop_reason_text.strip() if event_type == "stop_start" else None,
                       compatible_progress_status(new_status), now, new_status, now, now, new_status, now, process_id))
        if new_status == "finished":
            next_process = conn.execute("SELECT * FROM processes WHERE product_id = ? AND process_no > ? ORDER BY process_no LIMIT 1", (product_id, process["process_no"])).fetchone()
            if next_process and next_process["current_status"] == "not_started":
                next_status = next_process_status(next_process["process_type"] or process_type_for_name(next_process["name"]))
                conn.execute("UPDATE processes SET current_status=?, progress_status=?, updated_at=datetime('now','localtime') WHERE id=?", (next_status, compatible_progress_status(next_status), next_process["id"]))
        after = dict(conn.execute("SELECT * FROM processes WHERE id = ?", (process_id,)).fetchone())
        write_audit(conn, user, "operation_event", "processes", process_id, before, after, note.strip() or None)
        conn.commit()
    finally:
        conn.close()
    if event_type in ("setup_finish", "process_finish", "inspection_finish", "packing_finish"):
        return RedirectResponse("/mobile?saved=1", status_code=303)
    return RedirectResponse(f"/mobile/operation?product_id={product_id}&machine_id={machine_id}&process_id={process_id}&saved=1", status_code=303)


@app.get("/tablet", response_class=HTMLResponse)
@app.get("/tablet/{department}", response_class=HTMLResponse)
def tablet_page(request: Request, department: str = ""):
    filters = ["p.is_active = 1", "p.status IN ('進行中','保留')"]
    params = []
    if department:
        filters.append("COALESCE(m.department, m.category, '') = ?")
        params.append(department)
    process_rows = rows(f"""SELECT pr.*, p.product_no, p.name AS product_name, p.customer, p.due_date, p.status AS product_status,
                         m.code AS machine_code, m.name AS machine_name, m.department,
                         (SELECT event_time FROM operation_logs ol WHERE ol.process_id = pr.id ORDER BY datetime(event_time) DESC, ol.id DESC LIMIT 1) AS last_event_at
                         FROM processes pr JOIN products p ON p.id = pr.product_id
                         LEFT JOIN machines m ON m.id = COALESCE(pr.planned_machine_id, pr.default_machine_id)
                         WHERE {' AND '.join(filters)} ORDER BY COALESCE(p.due_date, '9999-12-31'), p.product_no, pr.process_no""", params)
    today = date.today().isoformat()
    return templates.TemplateResponse("tablet.html", {"request": request, "department": department, "processes": process_rows,
        "departments": rows("SELECT DISTINCT COALESCE(department, category) AS name FROM machines WHERE COALESCE(department, category) IS NOT NULL ORDER BY name"), "today": today})


@app.get("/masters/outsource", response_class=HTMLResponse)
def outsource_masters_page(request: Request):
    return templates.TemplateResponse("master_outsource.html", {"request": request,
        "vendors": rows("SELECT * FROM outsource_vendors ORDER BY is_active DESC, name"),
        "outsource_processes": rows("""SELECT op.*, v.name AS vendor_name FROM outsource_processes op
                                     LEFT JOIN outsource_vendors v ON v.id = op.default_vendor_id
                                     ORDER BY op.is_active DESC, op.name""")})


@app.post("/masters/outsource/vendors")
def add_outsource_vendor(request: Request, name: str = Form(...), main_process: str = Form(""), note: str = Form("")):
    user = current_user(request)
    if not user_can(user, "admin"):
        return RedirectResponse("/masters/outsource?error=permission", status_code=303)
    conn = get_db()
    try:
        conn.execute("INSERT INTO outsource_vendors(name, main_process, note) VALUES (?, ?, ?)", (name.strip(), main_process.strip(), note.strip()))
        vendor_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        write_audit(conn, user, "master_create", "outsource_vendors", vendor_id, after={"name": name})
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        return RedirectResponse("/masters/outsource?error=duplicate", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/outsource", status_code=303)


@app.post("/masters/outsource/processes")
def add_outsource_process(request: Request, name: str = Form(...), default_vendor_id: str = Form(""),
                          next_process_name: str = Form("研磨加工"), note: str = Form("")):
    user = current_user(request)
    if not user_can(user, "admin"):
        return RedirectResponse("/masters/outsource?error=permission", status_code=303)
    conn = get_db()
    try:
        conn.execute("INSERT INTO outsource_processes(name, default_vendor_id, next_process_name, note) VALUES (?, ?, ?, ?)",
                     (name.strip(), int(default_vendor_id) if default_vendor_id else None, next_process_name.strip(), note.strip()))
        process_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        write_audit(conn, user, "master_create", "outsource_processes", process_id, after={"name": name})
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        return RedirectResponse("/masters/outsource?error=duplicate", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/outsource", status_code=303)


@app.get("/outsource", response_class=HTMLResponse)
def outsource_page(
    request: Request,
    customer: str = "",
    product_no: str = "",
    product_name: str = "",
    vendor: str = "",
    process_name: str = "",
    status: str = "",
    start_date: str = "",
    end_date: str = "",
    error: str = "",
):
    filters = []
    params = []
    if customer.strip():
        filters.append("p.customer LIKE ?")
        params.append(f"%{customer.strip()}%")
    if product_no.strip():
        filters.append("p.product_no LIKE ?")
        params.append(f"%{product_no.strip()}%")
    if product_name.strip():
        filters.append("p.name LIKE ?")
        params.append(f"%{product_name.strip()}%")
    if vendor.strip():
        filters.append("v.name LIKE ?")
        params.append(f"%{vendor.strip()}%")
    if process_name.strip():
        filters.append("(pr.name LIKE ? OR op.name LIKE ?)")
        params.extend([f"%{process_name.strip()}%", f"%{process_name.strip()}%"])
    if status.strip():
        filters.append("ol.status = ?")
        params.append(status.strip())
    if start_date.strip():
        filters.append("date(ol.due_date) >= date(?)")
        params.append(start_date.strip())
    if end_date.strip():
        filters.append("date(ol.due_date) <= date(?)")
        params.append(end_date.strip())
    where_sql = ("WHERE " + " AND ".join(filters)) if filters else ""
    log_rows = rows(
        f"""SELECT ol.*, p.customer, p.product_no, p.name AS product_name,
                   pr.name AS process_name, pr.process_no,
                   v.name AS vendor_name, op.name AS outsource_process_name
            FROM outsource_logs ol
            JOIN products p ON p.id=ol.product_id
            JOIN processes pr ON pr.id=ol.process_id
            LEFT JOIN outsource_vendors v ON v.id=ol.vendor_id
            LEFT JOIN outsource_processes op ON op.id=ol.outsource_process_id
            {where_sql}
            ORDER BY CASE ol.status WHEN 'shipped' THEN 0 ELSE 1 END, ol.due_date, ol.id DESC""",
        params,
    )
    return templates.TemplateResponse("outsource.html", {"request": request, "user": current_user(request),
        "products": rows("SELECT * FROM products WHERE is_active=1 AND status IN ('進行中','保留') ORDER BY customer, product_no, name, id"),
        "processes": rows("""SELECT pr.*, p.customer, p.product_no, p.name AS product_name
                              FROM processes pr
                              JOIN products p ON p.id=pr.product_id
                              WHERE (pr.process_type='outsource' OR pr.name='外注')
                                AND p.is_active=1
                                AND p.status IN ('進行中','保留')
                              ORDER BY p.customer, p.product_no, p.name, pr.process_no, pr.id"""),
        "vendors": rows("SELECT * FROM outsource_vendors WHERE is_active=1 ORDER BY name"),
        "outsource_processes": rows("SELECT * FROM outsource_processes WHERE is_active=1 ORDER BY name"),
        "logs": log_rows,
        "search": {"customer": customer.strip(), "product_no": product_no.strip(), "product_name": product_name.strip(),
                   "vendor": vendor.strip(), "process_name": process_name.strip(), "status": status.strip(),
                   "start_date": start_date.strip(), "end_date": end_date.strip()},
        "error": error})


@app.post("/outsource/ship")
def outsource_ship(request: Request, product_id: int = Form(...), process_id: int = Form(...), vendor_id: int = Form(...),
                   outsource_process_id: str = Form(""), shipped_date: str = Form(...), due_date: str = Form(...), note: str = Form("")):
    user = current_user(request)
    if not user_can(user, "office", "manager", "admin", "president"):
        return RedirectResponse("/outsource?error=permission", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        process = conn.execute("SELECT * FROM processes WHERE id=? AND product_id=?", (process_id, product_id)).fetchone()
        if not process:
            conn.rollback(); return RedirectResponse("/outsource?error=process_mismatch", status_code=303)
        if (process["process_type"] or process_type_for_name(process["name"])) != "outsource" and process["name"] != "外注":
            conn.rollback(); return RedirectResponse("/outsource?error=process_not_outsource", status_code=303)
        conn.execute("""INSERT INTO outsource_logs(product_id, process_id, outsource_process_id, vendor_id, shipped_date, due_date, status, handled_by_user_id, note)
                        VALUES (?, ?, ?, ?, ?, ?, 'shipped', ?, ?)""", (product_id, process_id, int(outsource_process_id) if outsource_process_id else None, vendor_id, shipped_date, due_date, user["id"], note.strip()))
        conn.execute("UPDATE processes SET current_status='outsourcing', progress_status='in_progress', updated_at=datetime('now','localtime') WHERE id=?", (process_id,))
        write_audit(conn, user, "outsource_ship", "processes", process_id, after={"status": "outsourcing", "due_date": due_date}, reason=note.strip() or None)
        conn.commit()
    finally: conn.close()
    return RedirectResponse("/outsource", status_code=303)


@app.post("/outsource/{log_id}/return")
def outsource_return(log_id: int, request: Request, returned_date: str = Form(...), note: str = Form("")):
    user = current_user(request)
    if not user_can(user, "office", "manager", "admin", "president"):
        return RedirectResponse("/outsource?error=permission", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        record = conn.execute("SELECT * FROM outsource_logs WHERE id=?", (log_id,)).fetchone()
        if not record or record["status"] != "shipped":
            conn.rollback(); return RedirectResponse("/outsource?error=return", status_code=303)
        conn.execute("UPDATE outsource_logs SET returned_date=?, status='returned', note=COALESCE(note,'') || ? , updated_at=datetime('now','localtime') WHERE id=?", (returned_date, ("\n" + note.strip()) if note.strip() else "", log_id))
        conn.execute("UPDATE processes SET current_status='finished', progress_status='completed', actual_end_time=?, completed_at=?, updated_at=datetime('now','localtime') WHERE id=?", (returned_date, returned_date, record["process_id"]))
        next_process = conn.execute("SELECT * FROM processes WHERE product_id=? AND process_no > (SELECT process_no FROM processes WHERE id=?) ORDER BY process_no LIMIT 1", (record["product_id"], record["process_id"])).fetchone()
        if next_process:
            state = next_process_status(next_process["process_type"] or process_type_for_name(next_process["name"]))
            conn.execute("UPDATE processes SET current_status=?, progress_status=? WHERE id=?", (state, compatible_progress_status(state), next_process["id"]))
        write_audit(conn, user, "outsource_return", "outsource_logs", log_id, after={"returned_date": returned_date}, reason=note.strip() or None)
        conn.commit()
    finally: conn.close()
    return RedirectResponse("/outsource", status_code=303)


@app.get("/shipments", response_class=HTMLResponse)
def shipments_page(
    request: Request,
    customer: str = "",
    product_no: str = "",
    product_name: str = "",
    shipped_start: str = "",
    shipped_end: str = "",
    status: str = "",
    note: str = "",
):
    user = current_user(request)
    waiting = rows("""SELECT p.*, pr.id AS process_id, pr.current_status, pr.name AS process_name
                    FROM products p JOIN processes pr ON pr.product_id=p.id
                    WHERE p.is_active=1 AND p.status NOT IN ('キャンセル','完了')
                      AND pr.process_type='shipping' AND pr.current_status IN ('shipping_waiting','not_started')
                    ORDER BY p.due_date, p.product_no""")
    shipped_filters = []
    shipped_params = []
    if customer.strip():
        shipped_filters.append("p.customer LIKE ?")
        shipped_params.append(f"%{customer.strip()}%")
    if product_no.strip():
        shipped_filters.append("p.product_no LIKE ?")
        shipped_params.append(f"%{product_no.strip()}%")
    if product_name.strip():
        shipped_filters.append("p.name LIKE ?")
        shipped_params.append(f"%{product_name.strip()}%")
    if shipped_start.strip():
        shipped_filters.append("s.shipped_date >= ?")
        shipped_params.append(shipped_start.strip())
    if shipped_end.strip():
        shipped_filters.append("s.shipped_date <= ?")
        shipped_params.append(shipped_end.strip())
    if status.strip():
        shipped_filters.append("p.status = ?")
        shipped_params.append(status.strip())
    if note.strip():
        shipped_filters.append("s.note LIKE ?")
        shipped_params.append(f"%{note.strip()}%")
    where_sql = ("WHERE " + " AND ".join(shipped_filters)) if shipped_filters else ""
    shipped = rows(
        f"""SELECT s.*, p.customer, p.product_no, p.name AS product_name, p.quantity, p.status, u.username
            FROM shipments s JOIN products p ON p.id=s.product_id
            LEFT JOIN users u ON u.id=s.shipped_by_user_id
            {where_sql}
            ORDER BY s.shipped_date DESC, s.id DESC LIMIT 300""",
        shipped_params,
    )
    search = {
        "customer": customer.strip(),
        "product_no": product_no.strip(),
        "product_name": product_name.strip(),
        "shipped_start": shipped_start.strip(),
        "shipped_end": shipped_end.strip(),
        "status": status.strip(),
        "note": note.strip(),
    }
    return templates.TemplateResponse("shipments.html", {"request": request, "user": user, "waiting": waiting, "shipped": shipped, "search": search, "shipped_count": len(shipped)})


@app.post("/shipments/{product_id}")
def complete_shipment(product_id: int, request: Request, shipped_date: str = Form(...), note: str = Form("")):
    user = current_user(request)
    if not user_can(user, "office", "manager", "admin", "president"):
        return RedirectResponse("/shipments?error=permission", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        product = conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
        process = conn.execute("SELECT * FROM processes WHERE product_id=? AND process_type='shipping' ORDER BY process_no DESC LIMIT 1", (product_id,)).fetchone()
        if not product or not process:
            conn.rollback(); return RedirectResponse("/shipments?error=product", status_code=303)
        conn.execute("INSERT INTO shipments(product_id, shipped_date, shipped_by_user_id, note) VALUES (?, ?, ?, ?)", (product_id, shipped_date, user["id"], note.strip()))
        conn.execute("UPDATE processes SET current_status='shipped', progress_status='completed', actual_end_time=?, completed_at=? WHERE id=?", (shipped_date, shipped_date, process["id"]))
        conn.execute("UPDATE products SET status='完了', updated_at=datetime('now','localtime') WHERE id=?", (product_id,))
        write_audit(conn, user, "shipment_complete", "products", product_id, before={"status": product["status"]}, after={"status": "完了", "shipped_date": shipped_date}, reason=note.strip() or None)
        conn.commit()
    finally: conn.close()
    return RedirectResponse("/shipments", status_code=303)


def operation_log_report_rows(start_day: date, end_day: date, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    conditions = ["datetime(ol.event_time) >= datetime(?)", "datetime(ol.event_time) < datetime(?)"]
    params = [start_day.isoformat(), (end_day + timedelta(days=1)).isoformat()]
    if product_no.strip():
        conditions.append("p.product_no LIKE ?")
        params.append(f"%{product_no.strip()}%")
    if product_name.strip():
        conditions.append("p.name LIKE ?")
        params.append(f"%{product_name.strip()}%")
    if operator_id.strip():
        conditions.append("ol.operator_id = ?")
        params.append(operator_id.strip())
    if machine_id.strip():
        conditions.append("ol.machine_id = ?")
        params.append(machine_id.strip())
    if event_type.strip():
        conditions.append("ol.event_type = ?")
        params.append(event_type.strip())
    return rows(f"""SELECT ol.*, p.product_no, p.name AS product_name, p.customer, pr.name AS process_name,
                   pr.process_no, m.code AS machine_code, m.name AS machine_name, o.name AS operator_name,
                   r.name AS pause_reason_name, sr.name AS stop_reason_name
                   FROM operation_logs ol JOIN products p ON p.id=ol.product_id JOIN processes pr ON pr.id=ol.process_id
                   LEFT JOIN machines m ON m.id=ol.machine_id LEFT JOIN operators o ON o.id=ol.operator_id
                   LEFT JOIN pause_reasons r ON r.id=ol.pause_reason_id
                   LEFT JOIN stop_reasons sr ON sr.id=ol.stop_reason_id
                   WHERE {' AND '.join(conditions)}
                   ORDER BY datetime(ol.event_time), ol.id""", params)


def stop_intervals(logs):
    """Pair stop and pause start/resume events to produce downtime intervals."""
    open_events = {}
    intervals = []
    for log in logs:
        process_id = (log["process_id"], log["machine_id"])
        if log["event_type"] == "stop_start":
            open_events[(process_id, "stop")] = log
        elif log["event_type"] == "pause":
            open_events[(process_id, "pause")] = log
        elif log["event_type"] == "stop_resume" and (process_id, "stop") in open_events:
            started = open_events.pop((process_id, "stop"))
            try:
                minutes = max(0, math.ceil((datetime.fromisoformat(log["event_time"]) - datetime.fromisoformat(started["event_time"])).total_seconds() / 60))
            except (TypeError, ValueError):
                minutes = 0
            intervals.append({**dict(started), "interval_type": "停止", "resume_at": log["event_time"], "stop_resume_at": log["event_time"], "stop_minutes": minutes, "reason_name": started["stop_reason_name"], "reason_text": started["stop_reason_text"], "is_open": False})
        elif log["event_type"] == "resume" and (process_id, "pause") in open_events:
            started = open_events.pop((process_id, "pause"))
            try:
                minutes = max(0, math.ceil((datetime.fromisoformat(log["event_time"]) - datetime.fromisoformat(started["event_time"])).total_seconds() / 60))
            except (TypeError, ValueError):
                minutes = 0
            intervals.append({**dict(started), "interval_type": "中断", "resume_at": log["event_time"], "stop_resume_at": log["event_time"], "stop_minutes": minutes, "reason_name": started["pause_reason_name"], "reason_text": started["pause_reason_text"], "is_open": False})
    now = datetime.now()
    for (_key, interval_type), started in open_events.items():
        try:
            minutes = max(0, math.ceil((now - datetime.fromisoformat(started["event_time"])).total_seconds() / 60))
        except (TypeError, ValueError):
            minutes = 0
        is_stop = interval_type == "stop"
        intervals.append({**dict(started), "interval_type": "停止" if is_stop else "中断", "resume_at": None, "stop_resume_at": None, "stop_minutes": minutes, "reason_name": started["stop_reason_name"] if is_stop else started["pause_reason_name"], "reason_text": started["stop_reason_text"] if is_stop else started["pause_reason_text"], "is_open": True})
    return intervals


def stop_summary_rows(intervals, group_key):
    values = {}
    for interval in intervals:
        if group_key == "reason_name":
            name = interval.get("reason_name") or interval.get("reason_text") or "未設定"
        else:
            name = interval.get(group_key) or "未設定"
        row = values.setdefault(name, {"name": name, "count": 0, "minutes": 0})
        row["count"] += 1
        row["minutes"] += interval["stop_minutes"]
    return sorted(values.values(), key=lambda item: (-item["minutes"], item["name"]))


def record_query_string(start_date: str, end_date: str, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    return urlencode(
        {
            key: value
            for key, value in {
                "start_date": start_date,
                "end_date": end_date,
                "product_no": product_no.strip(),
                "product_name": product_name.strip(),
                "operator_id": operator_id.strip(),
                "machine_id": machine_id.strip(),
                "event_type": event_type.strip(),
            }.items()
            if value
        }
    )


def record_summaries(logs):
    group_map = {"工番別": "product_no", "工程別": "process_name", "作業者別": "operator_name", "機械別": "machine_name"}
    summaries = {}
    for label, key in group_map.items():
        values = {}
        for log in logs:
            name = log[key] or "未設定"
            row = values.setdefault(name, {"name": name, "events": 0, "good_qty": 0, "defect_qty": 0, "pauses": 0, "stops": 0})
            row["events"] += 1
            row["good_qty"] += log["good_qty"] or 0
            row["defect_qty"] += log["defect_qty"] or 0
            row["pauses"] += int(log["event_type"] == "pause")
            row["stops"] += int(log["event_type"] == "stop_start")
        summaries[label] = sorted(values.values(), key=lambda item: item["name"])
    return summaries


def record_context(start_date: str | None, end_date: str | None, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    start_day, end_day = summary_period_dates(start_date, end_date)
    logs = operation_log_report_rows(start_day, end_day, product_no, product_name, operator_id, machine_id, event_type)
    summaries = record_summaries(logs)
    intervals = stop_intervals(logs)
    stop_summaries = {
        "理由別": stop_summary_rows(intervals, "reason_name"),
        "機械別": stop_summary_rows(intervals, "machine_name"),
        "工程別": stop_summary_rows(intervals, "process_name"),
        "工番別": stop_summary_rows(intervals, "product_no"),
    }
    query = record_query_string(start_day.isoformat(), end_day.isoformat(), product_no, product_name, operator_id, machine_id, event_type)
    return {
        "logs": logs,
        "summaries": summaries,
        "stop_intervals": intervals,
        "stop_summaries": stop_summaries,
        "start_date": start_day.isoformat(),
        "end_date": end_day.isoformat(),
        "product_no": product_no.strip(),
        "product_name": product_name.strip(),
        "operator_id": operator_id.strip(),
        "machine_id": machine_id.strip(),
        "event_type": event_type.strip(),
        "query": query,
        "operators": rows("SELECT * FROM operators WHERE is_active = 1 ORDER BY code"),
        "machines": rows("SELECT * FROM machines WHERE is_active = 1 ORDER BY display_order, code"),
    }


@app.get("/records", response_class=HTMLResponse)
def operation_log_report_page(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    context = record_context(start_date, end_date, product_no, product_name, operator_id, machine_id, event_type)
    return templates.TemplateResponse("records.html", {"request": request, "can_export": current_user(request)["role"] != "worker", **context})


@app.get("/records/details", response_class=HTMLResponse)
def operation_log_details_page(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    context = record_context(start_date, end_date, product_no, product_name, operator_id, machine_id, event_type)
    return templates.TemplateResponse("records_details.html", {"request": request, "title": "イベント詳細", **context})


@app.get("/records/by-worker", response_class=HTMLResponse)
def records_by_worker_page(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    context = record_context(start_date, end_date, product_no, product_name, operator_id, machine_id, event_type)
    return templates.TemplateResponse("records_group.html", {"request": request, "title": "作業者別イベント集計", "items": context["summaries"]["作業者別"], "csv_url": f"/records/by-worker.csv?{context['query']}", **context})


@app.get("/records/by-machine", response_class=HTMLResponse)
def records_by_machine_page(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    context = record_context(start_date, end_date, product_no, product_name, operator_id, machine_id, event_type)
    return templates.TemplateResponse("records_group.html", {"request": request, "title": "機械別イベント集計", "items": context["summaries"]["機械別"], "csv_url": f"/records/by-machine.csv?{context['query']}", **context})


@app.get("/records/stop-analysis", response_class=HTMLResponse)
def records_stop_analysis_page(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    context = record_context(start_date, end_date, product_no, product_name, operator_id, machine_id, event_type)
    return templates.TemplateResponse("records_stop_analysis.html", {"request": request, "csv_url": f"/records/stop-analysis.csv?{context['query']}", **context})


@app.get("/records/stop-details", response_class=HTMLResponse)
def records_stop_details_page(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    context = record_context(start_date, end_date, product_no, product_name, operator_id, machine_id, event_type)
    return templates.TemplateResponse("records_stop_details.html", {"request": request, "csv_url": f"/records/stop-details.csv?{context['query']}", **context})


@app.get("/records.csv")
def operation_log_report_csv(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    if current_user(request)["role"] == "worker":
        return HTMLResponse("権限がありません。", status_code=403)
    context = record_context(start_date, end_date, product_no, product_name, operator_id, machine_id, event_type)
    logs = context["logs"]
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["工番", "客先", "品名", "工程", "機械", "作業者", "イベント", "作業区分", "発生日時", "中断理由", "停止理由", "停止理由メモ", "良品数", "不良数", "備考"])
    for log in logs:
        writer.writerow([log["product_no"], log["customer"], log["product_name"], log["process_name"], log["machine_name"], log["operator_name"], log["event_type"], work_phase_label(log["work_phase"]), log["event_time"], log["pause_reason_name"] or log["pause_reason_text"], log["stop_reason_name"], log["stop_reason_text"], log["good_qty"], log["defect_qty"], log["note"]])
    writer.writerow([])
    writer.writerow(["区分", "工番", "工程", "機械", "開始時刻", "再開時刻", "時間(分)", "理由", "理由メモ", "状態"])
    for interval in context["stop_intervals"]:
        writer.writerow([interval["interval_type"], interval["product_no"], interval["process_name"], interval["machine_name"], interval["event_time"], interval["resume_at"] or "", interval["stop_minutes"], interval["reason_name"] or "", interval["reason_text"] or "", "継続中" if interval["is_open"] else "再開済み"])
    return csv_response(output, "mes_operation_logs.csv")


def records_group_csv(items, filename: str, title: str, context: dict):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([title])
    writer.writerow(["期間", context["start_date"], context["end_date"]])
    writer.writerow(["名称", "イベント数", "中断回数", "停止回数", "良品数", "不良数"])
    for item in items:
        writer.writerow([item["name"], item["events"], item["pauses"], item["stops"], item["good_qty"], item["defect_qty"]])
    return csv_response(output, filename)


@app.get("/records/by-worker.csv")
def records_by_worker_csv(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    if current_user(request)["role"] == "worker":
        return HTMLResponse("権限がありません。", status_code=403)
    context = record_context(start_date, end_date, product_no, product_name, operator_id, machine_id, event_type)
    return records_group_csv(context["summaries"]["作業者別"], "records_by_worker.csv", "作業者別イベント集計", context)


@app.get("/records/by-machine.csv")
def records_by_machine_csv(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    if current_user(request)["role"] == "worker":
        return HTMLResponse("権限がありません。", status_code=403)
    context = record_context(start_date, end_date, product_no, product_name, operator_id, machine_id, event_type)
    return records_group_csv(context["summaries"]["機械別"], "records_by_machine.csv", "機械別イベント集計", context)


@app.get("/records/stop-analysis.csv")
def records_stop_analysis_csv(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    if current_user(request)["role"] == "worker":
        return HTMLResponse("権限がありません。", status_code=403)
    context = record_context(start_date, end_date, product_no, product_name, operator_id, machine_id, event_type)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["分類", "名称", "回数", "時間(分)"])
    for label, items in context["stop_summaries"].items():
        for item in items:
            writer.writerow([label, item["name"], item["count"], item["minutes"]])
    return csv_response(output, "records_stop_analysis.csv")


@app.get("/records/stop-details.csv")
def records_stop_details_csv(request: Request, start_date: str | None = None, end_date: str | None = None, product_no: str = "", product_name: str = "", operator_id: str = "", machine_id: str = "", event_type: str = ""):
    if current_user(request)["role"] == "worker":
        return HTMLResponse("権限がありません。", status_code=403)
    context = record_context(start_date, end_date, product_no, product_name, operator_id, machine_id, event_type)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["区分", "工番", "品名", "工程", "機械", "開始時刻", "再開時刻", "時間(分)", "理由", "理由メモ", "状態"])
    for item in context["stop_intervals"]:
        writer.writerow([item["interval_type"], item["product_no"], item["product_name"], item["process_name"], item["machine_name"], item["event_time"], item["resume_at"] or "", item["stop_minutes"], item["reason_name"] or "", item["reason_text"] or "", "継続中" if item["is_open"] else "再開済み"])
    return csv_response(output, "records_stop_details.csv")


@app.get("/masters/users", response_class=HTMLResponse)
def users_page(request: Request, status_filter: str = "active"):
    actor = current_user(request)
    if not is_system_admin_user(actor):
        return HTMLResponse("権限がありません。", status_code=403)
    placeholder_filter = """
        NOT (
            COALESCE(u.login_id, '') = ''
            AND COALESCE(u.employee_no, '') = ''
            AND COALESCE(u.display_name, '') = ''
            AND lower(COALESCE(u.username, '')) IN ('worker','office','manager','admin','president','system_admin','factory_manager')
        )
    """
    if status_filter == "retired":
        where = f"WHERE u.is_active = 0 AND {placeholder_filter}"
    elif status_filter == "all":
        where = f"WHERE {placeholder_filter}"
    else:
        status_filter = "active"
        where = f"WHERE u.is_active = 1 AND {placeholder_filter}"
    users = rows(
        f"""
        SELECT u.*, o.name AS operator_name, r.role_name
        FROM users u
        LEFT JOIN operators o ON o.id = u.operator_id
        LEFT JOIN roles r ON r.role_key = u.role
        {where}
        ORDER BY u.is_active DESC, COALESCE(u.login_id, u.employee_no, u.username), u.id
        """
    )
    return templates.TemplateResponse(
        "master_users.html",
        {
            "request": request,
            "current_user": actor,
            "users": users,
            "operators": rows("SELECT * FROM operators WHERE is_active=1 ORDER BY code"),
            "roles": active_role_rows(),
            "status_filter": status_filter,
        },
    )


@app.post("/masters/users")
def add_user(request: Request, employee_no: str = Form(...), username: str = Form(...), password: str = Form(...), role: str = Form("worker"), operator_id: str = Form(""), is_operator: str = Form("0")):
    actor = current_user(request)
    employee_no = employee_no.strip()
    username = username.strip()
    if not is_system_admin_user(actor) or not role_exists(role) or not employee_no or not username or not password:
        return RedirectResponse("/masters/users?error=validation", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        conn.execute(
            """
            INSERT INTO users(employee_no, login_id, username, display_name, password_hash, role, operator_id, is_operator, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (employee_no, employee_no, username, username, hash_password(password), role, int(operator_id) if operator_id else None, 1 if is_operator == "1" else 0),
        )
        new_user = conn.execute(
            "SELECT * FROM users WHERE login_id = ? OR employee_no = ? ORDER BY id DESC LIMIT 1",
            (employee_no, employee_no),
        ).fetchone()
        write_audit(conn, actor, "user_create", "users", new_user["id"] if new_user else None, after=dict(new_user) if new_user else {"employee_no": employee_no, "username": username, "role": role})
        conn.commit()
    except Exception:
        conn.rollback()
        startup_logger.exception("user create failed employee_no=%s", employee_no)
        return RedirectResponse("/masters/users?error=duplicate", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/users", status_code=303)


@app.post("/masters/users/{user_id}")
def update_user(user_id: int, request: Request, login_id: str = Form(...), display_name: str = Form(...), role: str = Form(...), operator_id: str = Form(""), is_operator: str = Form("0"), temporary_password: str = Form("")):
    actor = current_user(request)
    login_id = login_id.strip()
    display_name = display_name.strip()
    if not is_system_admin_user(actor) or not role_exists(role) or not login_id or not display_name:
        return RedirectResponse("/masters/users?error=validation", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        before = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not before:
            conn.rollback()
            return RedirectResponse("/masters/users?error=user_missing", status_code=303)
        if before["id"] == actor["id"] and role not in ("system_admin", "admin"):
            conn.rollback()
            return RedirectResponse("/masters/users?error=self_admin_remove", status_code=303)
        if before["role"] in ("system_admin", "admin") and role not in ("system_admin", "admin") and active_system_admin_count(conn, user_id) <= 0:
            conn.rollback()
            return RedirectResponse("/masters/users?error=last_system_admin", status_code=303)
        password_sql, password_params = ("", []) if not temporary_password else (", password_hash=?", [hash_password(temporary_password)])
        conn.execute(
            f"UPDATE users SET login_id=?, employee_no=?, username=?, display_name=?, role=?, operator_id=?, is_operator=? {password_sql}, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            [login_id, login_id, display_name, display_name, role, int(operator_id) if operator_id else None, 1 if is_operator == "1" else 0, *password_params, user_id],
        )
        after = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        write_audit(conn, actor, "user_update", "users", user_id, dict(before), dict(after))
        conn.commit()
    except Exception:
        conn.rollback()
        startup_logger.exception("user update failed user_id=%s", user_id)
        return RedirectResponse("/masters/users?error=duplicate", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/users", status_code=303)


@app.post("/masters/users/{user_id}/retire")
def retire_user(user_id: int, request: Request, retire_reason: str = Form(...)):
    actor = current_user(request)
    reason = retire_reason.strip()
    if not is_system_admin_user(actor):
        return RedirectResponse("/masters/users?error=permission", status_code=303)
    if not reason:
        return RedirectResponse("/masters/users?error=retire_reason_required", status_code=303)
    if actor and actor["id"] == user_id:
        return RedirectResponse("/masters/users?error=self_retire", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        before = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not before:
            conn.rollback()
            return RedirectResponse("/masters/users?error=user_missing", status_code=303)
        if before["role"] in ("system_admin", "admin") and active_system_admin_count(conn, user_id) <= 0:
            conn.rollback()
            return RedirectResponse("/masters/users?error=last_system_admin", status_code=303)
        conn.execute(
            """
            UPDATE users
            SET is_active = 0,
                deleted_at = CURRENT_TIMESTAMP,
                deleted_by = ?,
                delete_reason = ?,
                is_operator = 0,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (actor["id"], reason, user_id),
        )
        after = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        write_audit(conn, actor, "user_retire", "users", user_id, dict(before), dict(after), reason=reason)
        conn.commit()
    except Exception:
        conn.rollback()
        startup_logger.exception("user retire failed user_id=%s", user_id)
        return RedirectResponse("/masters/users?error=retire_failed", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/users?retired=1", status_code=303)


@app.get("/masters/roles", response_class=HTMLResponse)
def roles_page(request: Request):
    actor = current_user(request)
    if not is_system_admin_user(actor):
        return HTMLResponse("権限がありません。", status_code=403)
    role_rows = active_role_rows()
    permission_rows = rows(
        """
        SELECT rp.*, r.role_key
        FROM role_permissions rp
        JOIN roles r ON r.id = rp.role_id
        ORDER BY r.role_key, rp.permission_key
        """
    )
    permissions_by_role = {}
    for item in permission_rows:
        permissions_by_role.setdefault(item["role_key"], set()).add(item["permission_key"])
    user_counts = {row["role"]: row["count"] for row in rows("SELECT role, COUNT(*) AS count FROM users WHERE is_active = 1 GROUP BY role")}
    return templates.TemplateResponse(
        "master_roles.html",
        {
            "request": request,
            "roles": role_rows,
            "permission_catalog": ROLE_PERMISSION_CATALOG,
            "permissions_by_role": permissions_by_role,
            "user_counts": user_counts,
            "protected_role_keys": PROTECTED_ROLE_KEYS,
        },
    )


@app.post("/masters/roles")
def add_role(request: Request, role_key: str = Form(...), role_name: str = Form(...), description: str = Form("")):
    actor = current_user(request)
    role_key = role_key.strip()
    role_name = role_name.strip()
    if not is_system_admin_user(actor) or not re.match(r"^[a-zA-Z0-9_]+$", role_key) or not role_name:
        return RedirectResponse("/masters/roles?error=validation", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        conn.execute(
            "INSERT INTO roles(role_key, role_name, description, is_system_role, is_active) VALUES (?, ?, ?, 0, 1)",
            (role_key, role_name, description.strip()),
        )
        role = conn.execute("SELECT * FROM roles WHERE role_key = ?", (role_key,)).fetchone()
        write_audit(conn, actor, "role_create", "roles", role["id"] if role else None, after=dict(role) if role else {"role_key": role_key})
        conn.commit()
    except Exception:
        conn.rollback()
        startup_logger.exception("role create failed role_key=%s", role_key)
        return RedirectResponse("/masters/roles?error=duplicate", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/roles", status_code=303)


@app.post("/masters/roles/{role_id}")
def update_role(role_id: int, request: Request, role_key: str = Form(...), role_name: str = Form(...), description: str = Form(""), permissions: list[str] = Form([])):
    actor = current_user(request)
    role_key = role_key.strip()
    role_name = role_name.strip()
    if not is_system_admin_user(actor) or not role_name:
        return RedirectResponse("/masters/roles?error=validation", status_code=303)
    allowed_permissions = {key for key, _label in ROLE_PERMISSION_CATALOG}
    selected = [key for key in permissions if key in allowed_permissions]
    conn = get_db()
    try:
        conn.execute("BEGIN")
        before = conn.execute("SELECT * FROM roles WHERE id = ?", (role_id,)).fetchone()
        if not before:
            conn.rollback()
            return RedirectResponse("/masters/roles?error=role_missing", status_code=303)
        final_key = before["role_key"] if before["is_system_role"] else role_key
        if not re.match(r"^[a-zA-Z0-9_]+$", final_key):
            conn.rollback()
            return RedirectResponse("/masters/roles?error=validation", status_code=303)
        conn.execute(
            """
            UPDATE roles
            SET role_key = ?, role_name = ?, description = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (final_key, role_name, description.strip(), role_id),
        )
        if final_key != before["role_key"]:
            conn.execute("UPDATE users SET role = ?, updated_at = CURRENT_TIMESTAMP WHERE role = ?", (final_key, before["role_key"]))
        conn.execute("DELETE FROM role_permissions WHERE role_id = ?", (role_id,))
        for permission_key in selected:
            conn.execute(
                "INSERT INTO role_permissions(role_id, permission_key, allowed) VALUES (?, ?, 1)",
                (role_id, permission_key),
            )
        after = conn.execute("SELECT * FROM roles WHERE id = ?", (role_id,)).fetchone()
        write_audit(conn, actor, "role_update", "roles", role_id, dict(before), {"role": dict(after), "permissions": selected})
        conn.commit()
    except Exception:
        conn.rollback()
        startup_logger.exception("role update failed role_id=%s", role_id)
        return RedirectResponse("/masters/roles?error=duplicate", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/roles", status_code=303)


@app.post("/masters/roles/{role_id}/delete")
def delete_role(role_id: int, request: Request):
    actor = current_user(request)
    if not is_system_admin_user(actor):
        return RedirectResponse("/masters/roles?error=permission", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        role = conn.execute("SELECT * FROM roles WHERE id = ?", (role_id,)).fetchone()
        if not role:
            conn.rollback()
            return RedirectResponse("/masters/roles?error=role_missing", status_code=303)
        if role["role_key"] in PROTECTED_ROLE_KEYS or role["is_system_role"]:
            conn.rollback()
            return RedirectResponse("/masters/roles?error=protected_role", status_code=303)
        if actor and actor["role"] == role["role_key"]:
            conn.rollback()
            return RedirectResponse("/masters/roles?error=self_role_delete", status_code=303)
        affected = conn.execute("SELECT COUNT(*) AS count FROM users WHERE role = ?", (role["role_key"],)).fetchone()["count"]
        conn.execute("UPDATE users SET role = 'worker', updated_at = CURRENT_TIMESTAMP WHERE role = ?", (role["role_key"],))
        conn.execute("DELETE FROM role_permissions WHERE role_id = ?", (role_id,))
        conn.execute("DELETE FROM roles WHERE id = ?", (role_id,))
        write_audit(conn, actor, "role_delete", "roles", role_id, before=dict(role), after={"deleted": True, "users_moved_to_worker": affected})
        conn.commit()
    except Exception:
        conn.rollback()
        startup_logger.exception("role delete failed role_id=%s", role_id)
        return RedirectResponse("/masters/roles?error=delete_failed", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/roles?deleted=1", status_code=303)


@app.get("/masters/reasons", response_class=HTMLResponse)
def reasons_page(request: Request):
    actor = current_user(request)
    if not is_system_admin_user(actor):
        return HTMLResponse("権限がありません。", status_code=403)
    general_reasons = rows("SELECT * FROM reason_masters ORDER BY reason_type, is_active DESC, id")
    reasons_by_type = {"delete": [], "cancel": [], "hold": []}
    for item in general_reasons:
        reasons_by_type.setdefault(item["reason_type"], []).append(item)
    return templates.TemplateResponse(
        "master_reasons.html",
        {
            "request": request,
            "pause_reasons": rows("SELECT * FROM pause_reasons ORDER BY is_active DESC, id"),
            "stop_reasons": rows("SELECT * FROM stop_reasons ORDER BY is_active DESC, id"),
            "reasons_by_type": reasons_by_type,
        },
    )


REASON_KIND_TABLES = {
    "pause": ("pause_reasons", None),
    "stop": ("stop_reasons", None),
    "general": ("reason_masters", {"delete", "cancel", "hold"}),
}


def reason_kind_config(reason_kind: str):
    config = REASON_KIND_TABLES.get(reason_kind)
    if not config:
        raise HTTPException(status_code=404, detail="Reason kind not found")
    return config


def reason_used_count(conn, reason_kind: str, reason_id: int):
    if reason_kind == "pause":
        return conn.execute(
            "SELECT COUNT(*) AS count FROM operation_logs WHERE pause_reason_id = ?",
            (reason_id,),
        ).fetchone()["count"]
    if reason_kind == "stop":
        log_count = conn.execute(
            "SELECT COUNT(*) AS count FROM operation_logs WHERE stop_reason_id = ?",
            (reason_id,),
        ).fetchone()["count"]
        process_count = conn.execute(
            "SELECT COUNT(*) AS count FROM processes WHERE stop_reason_id = ?",
            (reason_id,),
        ).fetchone()["count"]
        return log_count + process_count
    return 0


@app.post("/masters/reasons/{reason_kind}/{reason_id}/update")
def update_reason(
    reason_kind: str,
    reason_id: int,
    request: Request,
    name: str = Form(...),
    note: str = Form(""),
    reason_type: str = Form(""),
):
    user = current_user(request)
    if not is_system_admin_user(user):
        return RedirectResponse("/masters/reasons?error=permission", status_code=303)
    clean_name = name.strip()
    clean_note = note.strip()
    table, valid_types = reason_kind_config(reason_kind)
    if not clean_name:
        return RedirectResponse("/masters/reasons?error=validation", status_code=303)
    final_type = reason_type.strip() if reason_kind == "general" else None
    if valid_types is not None and final_type not in valid_types:
        return RedirectResponse("/masters/reasons?error=validation", status_code=303)

    conn = get_db()
    try:
        conn.execute("BEGIN")
        before = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (reason_id,)).fetchone()
        if not before:
            conn.rollback()
            return RedirectResponse("/masters/reasons?error=reason_missing", status_code=303)
        if reason_kind == "general":
            duplicate = conn.execute(
                "SELECT id FROM reason_masters WHERE reason_type = ? AND name = ? AND id <> ?",
                (final_type, clean_name, reason_id),
            ).fetchone()
            if duplicate:
                conn.rollback()
                return RedirectResponse("/masters/reasons?error=duplicate", status_code=303)
            conn.execute(
                """
                UPDATE reason_masters
                SET reason_type = ?, name = ?, note = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (final_type, clean_name, clean_note, reason_id),
            )
        else:
            duplicate = conn.execute(
                f"SELECT id FROM {table} WHERE name = ? AND id <> ?",
                (clean_name, reason_id),
            ).fetchone()
            if duplicate:
                conn.rollback()
                return RedirectResponse("/masters/reasons?error=duplicate", status_code=303)
            conn.execute(
                f"UPDATE {table} SET name = ?, note = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (clean_name, clean_note, reason_id),
            )
        after = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (reason_id,)).fetchone()
        write_audit(conn, user, "master_update", table, reason_id, dict(before), dict(after))
        conn.commit()
    except HTTPException:
        raise
    except Exception:
        conn.rollback()
        startup_logger.exception("reason update failed kind=%s id=%s", reason_kind, reason_id)
        return RedirectResponse("/masters/reasons?error=update_failed", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/reasons?updated=1", status_code=303)


@app.post("/masters/reasons/{reason_kind}/{reason_id}/delete")
def delete_reason(reason_kind: str, reason_id: int, request: Request):
    user = current_user(request)
    if not is_system_admin_user(user):
        return RedirectResponse("/masters/reasons?error=permission", status_code=303)
    table, _valid_types = reason_kind_config(reason_kind)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        before = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (reason_id,)).fetchone()
        if not before:
            conn.rollback()
            return RedirectResponse("/masters/reasons?error=reason_missing", status_code=303)
        used_count = reason_used_count(conn, reason_kind, reason_id)
        if used_count:
            conn.execute(f"UPDATE {table} SET is_active = 0, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (reason_id,))
            after = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (reason_id,)).fetchone()
            write_audit(
                conn,
                user,
                "master_disable",
                table,
                reason_id,
                dict(before),
                {"reason": dict(after), "used_count": used_count},
            )
            conn.commit()
            return RedirectResponse("/masters/reasons?disabled=1", status_code=303)
        conn.execute(f"DELETE FROM {table} WHERE id = ?", (reason_id,))
        write_audit(conn, user, "master_delete", table, reason_id, dict(before), {"deleted": True})
        conn.commit()
    except HTTPException:
        raise
    except Exception:
        conn.rollback()
        startup_logger.exception("reason delete failed kind=%s id=%s", reason_kind, reason_id)
        return RedirectResponse("/masters/reasons?error=delete_failed", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/reasons?deleted=1", status_code=303)


@app.post("/masters/reasons/general")
def add_general_reason(request: Request, reason_type: str = Form(...), name: str = Form(...), note: str = Form("")):
    user = current_user(request)
    if not is_system_admin_user(user):
        return RedirectResponse("/masters/reasons?error=permission", status_code=303)
    if reason_type not in {"delete", "cancel", "hold"} or not name.strip():
        return RedirectResponse("/masters/reasons?error=validation", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        conn.execute(
            "INSERT INTO reason_masters(reason_type, name, note) VALUES (?, ?, ?)",
            (reason_type, name.strip(), note.strip()),
        )
        reason = conn.execute(
            "SELECT * FROM reason_masters WHERE reason_type = ? AND name = ? ORDER BY id DESC LIMIT 1",
            (reason_type, name.strip()),
        ).fetchone()
        write_audit(conn, user, "master_create", "reason_masters", reason["id"] if reason else None, after=dict(reason) if reason else {"reason_type": reason_type, "name": name})
        conn.commit()
    except Exception:
        conn.rollback()
        return RedirectResponse("/masters/reasons?error=duplicate", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/reasons", status_code=303)


@app.post("/masters/pause-reasons")
def add_pause_reason(request: Request, name: str = Form(...), note: str = Form("")):
    user = current_user(request)
    if not is_system_admin_user(user):
        return RedirectResponse("/masters/reasons?error=permission", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        conn.execute("INSERT INTO pause_reasons(name,note) VALUES (?,?)", (name.strip(), note.strip()))
        reason = conn.execute("SELECT * FROM pause_reasons WHERE name = ? ORDER BY id DESC LIMIT 1", (name.strip(),)).fetchone()
        write_audit(conn, user, "master_create", "pause_reasons", reason["id"] if reason else None, after=dict(reason) if reason else {"name": name})
        conn.commit()
    except Exception:
        conn.rollback()
        return RedirectResponse("/masters/reasons?error=duplicate", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/reasons", status_code=303)


@app.post("/masters/stop-reasons")
def add_stop_reason(request: Request, name: str = Form(...), note: str = Form("")):
    user = current_user(request)
    if not is_system_admin_user(user):
        return RedirectResponse("/masters/reasons?error=permission", status_code=303)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        conn.execute("INSERT INTO stop_reasons(name,note) VALUES (?,?)", (name.strip(), note.strip()))
        reason = conn.execute("SELECT * FROM stop_reasons WHERE name = ? ORDER BY id DESC LIMIT 1", (name.strip(),)).fetchone()
        write_audit(conn, user, "master_create", "stop_reasons", reason["id"] if reason else None, after=dict(reason) if reason else {"name": name})
        conn.commit()
    except Exception:
        conn.rollback()
        return RedirectResponse("/masters/reasons?error=duplicate", status_code=303)
    finally:
        conn.close()
    return RedirectResponse("/masters/reasons", status_code=303)
