"""
M3 故障分析 — 資料與稽核紀錄（共用 PostgreSQL，docs/06 第 6 節；寫法照 M5 的 store.py）

用到的共用資料表：
- cases：只讀，確認案件存在並鎖住那一列（同一個案件的寫入排隊，稽核雜湊鏈的順序才不會亂）
- fault_analyses：一次分析一列，只新增、不修改，所以模型原判一定保留。
  label、confidence、low_confidence、model_version 放在欄位（整合頁、M5 讀得到），其餘放 data（JSONB）
- audit_logs：建立分析、主管覆核、被擋下的操作。一律用 app/common/audit.py 寫，五個模組串在同一條防竄改的鏈上。
  主管覆核只寫成稽核事件（不改 fault_analyses），整合頁的「人工決策」也看得到
- idempotency_keys：防重複送出；同一個人用同一個 Idempotency-Key 重送，回傳第一次的結果
- telemetry_readings：CSV 匯入的感測資料，主管按按鈕時依設備和時間抓出來分析（只新增，重複不覆蓋）
- case_inputs、intake_drafts：只讀，按按鈕時取案件的地點、設備、事發時間與時間精度

會改資料的操作都在同一個交易裡完成：寫資料、寫稽核紀錄、記住結果；任何一步失敗就全部復原。
"""

import hashlib
import json
from datetime import datetime
from typing import Any, Callable
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from app.common import audit, db
from app.common.auth import Actor
from app.common.errors import ApiError
from app.modules.fault_analysis.domain import MODULE, NUMERIC_FIELDS

CREATE_ACTION = "fault_analysis_create"
REVIEW_ACTION = "fault_analysis_review"
IMPORT_ACTION = "telemetry_import"


# ---------- 小工具 ----------

def as_uuid(value: str) -> str | None:
    """ID 一律是 UUID；格式不對回 None（呼叫端當作找不到），不讓資料庫出錯。"""
    try:
        return str(UUID(str(value)))
    except ValueError:
        return None


def case_not_found() -> ApiError:
    return ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=MODULE)


def analysis_not_found() -> ApiError:
    return ApiError(404, "FAULT_ANALYSIS_NOT_FOUND", "找不到這筆故障分析", module=MODULE)


def _fingerprint(request: dict[str, Any]) -> str:
    """請求內容的「指紋」：同一個 Idempotency-Key 如果換了內容，指紋就不一樣。"""
    return hashlib.sha256(json.dumps(request, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


# ---------- 案件 ----------

def lock_case(conn: psycopg.Connection, case_id: str) -> None:
    """確認案件存在並鎖住；找不到回 404。"""
    case_id = as_uuid(case_id)
    if case_id is None or conn.execute("SELECT 1 FROM cases WHERE case_id = %s FOR UPDATE",
                                       (case_id,)).fetchone() is None:
        raise case_not_found()


def case_exists(case_id: str) -> bool:
    case_id = as_uuid(case_id)
    if case_id is None:
        return False
    with db.connect() as conn:
        return conn.execute("SELECT 1 FROM cases WHERE case_id = %s", (case_id,)).fetchone() is not None


def evidence_belongs_to_case(case_id: str, evidence_ids: list[str]) -> bool:
    """
    source_evidence_ids 的每一個都要在共用的 evidence 表裡，而且屬於同一個案件（docs/06 第 5.2 節）。
    格式不對、不存在、屬於別的案件都一樣回 False，不區分是哪一種（不洩漏別的案件有沒有這個 ID）。
    """
    wanted = {as_uuid(evidence_id) for evidence_id in evidence_ids}
    if not wanted:
        return True
    if None in wanted:
        return False
    with db.connect() as conn:
        found = conn.execute("SELECT count(*) FROM evidence WHERE case_id = %s AND evidence_id = ANY(%s)",
                             (as_uuid(case_id), list(wanted))).fetchone()[0]
    return found == len(wanted)


def evidence_not_found() -> ApiError:
    return ApiError(404, "EVIDENCE_NOT_FOUND", "找不到引用的證據", module=MODULE)


# ---------- 防重複送出 ----------

def run_once(actor: Actor, idempotency_key: str | None, request: dict[str, Any],
             operation: Callable[[psycopg.Connection], dict[str, Any]], status_code: int) -> tuple[dict[str, Any], bool]:
    """
    在同一個交易裡執行 operation，回傳 (結果, 是否為重送)。
    有帶 Idempotency-Key 時：同一個人用同一個 key 重送，直接回傳第一次的結果，不會再做一次；
    同一個 key 換了內容回 409。沒帶 key 就照常執行（docs/06 第 5.1 節：要「接受」key）。
    status_code：這支 API 成功時的回應碼（建立分析 201、覆核 200），記在共用的 idempotency_keys。
    """
    with db.connect() as conn, conn.transaction():
        if idempotency_key is not None:
            fingerprint = _fingerprint(request)
            # 先「佔住」這個 key；別人正在用同一個 key 的話，會在這裡等它做完
            claimed = conn.execute(
                "INSERT INTO idempotency_keys (actor_id, idempotency_key, fingerprint) VALUES (%s, %s, %s) "
                "ON CONFLICT DO NOTHING RETURNING 1", (actor.actor_id, idempotency_key, fingerprint)).fetchone()
            if not claimed:
                saved = conn.execute(
                    "SELECT fingerprint, response FROM idempotency_keys WHERE actor_id = %s AND idempotency_key = %s",
                    (actor.actor_id, idempotency_key)).fetchone()
                if saved[0] != fingerprint:
                    raise ApiError(409, "IDEMPOTENCY_KEY_REUSED", "這個 Idempotency-Key 已經用在不同的請求上",
                                   module=MODULE)
                return saved[1], True
        result = operation(conn)
        if idempotency_key is not None:
            conn.execute("UPDATE idempotency_keys SET status_code = %s, response = %s "
                         "WHERE actor_id = %s AND idempotency_key = %s",
                         (status_code, Jsonb(result), actor.actor_id, idempotency_key))
        return result, False


# ---------- 寫入 ----------

def insert_analysis(conn: psycopg.Connection, record: dict[str, Any]) -> None:
    """新增一筆分析（呼叫前要先 lock_case）。只新增、不修改：模型原判一定保留。"""
    conn.execute(
        "INSERT INTO fault_analyses (fault_analysis_id, case_id, label, confidence, low_confidence, model_version, data) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (record["fault_analysis_id"], record["case_id"], record["label"], record["confidence"],
         record["low_confidence"], record["model_version"], Jsonb(record)))


def append_audit(conn: psycopg.Connection, case_id: str, action: str, actor: Actor, before: Any, after: Any,
                 request_id: str, **extra: Any) -> dict[str, Any]:
    """寫一筆稽核紀錄（呼叫前要先 lock_case）。"""
    return audit.append(conn, MODULE, audit.new_event(case_id, action, actor, before, after, request_id, **extra))


def write_security_rejection(case_id: str | None, actor: Actor, attempted_action: str, reason: str,
                             **extra: Any) -> None:
    """
    被擋下的操作（角色不對、身分不符、覆核衝突）：原本的交易不做任何改變，
    另外開一個交易留下「誰想做什麼、為什麼被擋」。案件不存在時沒有鏈可以接，就不寫。
    """
    case_id = as_uuid(case_id) if case_id else None
    if case_id is None:
        return
    with db.connect() as conn, conn.transaction():
        if conn.execute("SELECT 1 FROM cases WHERE case_id = %s FOR UPDATE", (case_id,)).fetchone() is None:
            return
        snapshot = {"module": MODULE}
        append_audit(conn, case_id, "security_rejection", actor, snapshot, snapshot, str(uuid4()),
                     attempted_action=attempted_action, reason=reason, **extra)


# ---------- 感測資料 ----------

def asset_exists(conn: psycopg.Connection, site_code: str, asset_id: str) -> bool:
    return conn.execute("SELECT 1 FROM assets WHERE site_code = %s AND asset_id = %s",
                        (site_code, asset_id)).fetchone() is not None


def insert_readings(conn: psycopg.Connection, readings: list[dict[str, Any]], *, site_code: str, asset_id: str,
                    telemetry_dataset_id: str, is_demo: bool, import_batch_id: str, imported_by: str) -> int:
    """寫入感測資料，回傳實際新增幾筆。同設備同時間已有資料就跳過，不覆蓋。"""
    columns = ", ".join(NUMERIC_FIELDS)
    placeholders = ", ".join(["%s"] * len(NUMERIC_FIELDS))
    statement = (f"INSERT INTO telemetry_readings (site_code, asset_id, observed_at, {columns}, telemetry_dataset_id, "
                 f"is_demo, import_batch_id, imported_by) VALUES (%s, %s, %s, {placeholders}, %s, %s, %s, %s) "
                 "ON CONFLICT (site_code, asset_id, observed_at) DO NOTHING")
    rows = [(site_code, asset_id, reading["observed_at"], *(reading[name] for name in NUMERIC_FIELDS),
             telemetry_dataset_id, is_demo, import_batch_id, imported_by) for reading in readings]
    with conn.cursor() as cursor:
        cursor.executemany(statement, rows)
        return cursor.rowcount


def case_intake(conn: psycopg.Connection, case_id: str) -> tuple[dict[str, Any] | None, str | None]:
    """案件最新的報修欄位，和事發時間的精度（hour／day／approx／manual，沒有經過 M1 草稿時是 None）。"""
    row = conn.execute("SELECT data FROM case_inputs WHERE case_id = %s ORDER BY created_at DESC LIMIT 1",
                       (case_id,)).fetchone()
    if row is None:
        return None, None
    draft = conn.execute("SELECT draft ->> 'observed_at_precision' FROM intake_drafts WHERE case_id = %s",
                         (case_id,)).fetchone()
    return row[0], draft[0] if draft else None


def readings_between(conn: psycopg.Connection, site_code: str, asset_id: str, start: datetime,
                     end: datetime) -> list[dict[str, Any]]:
    """一台設備 start（含）到 end（不含）的資料，依時間排序。"""
    columns = ("observed_at", *NUMERIC_FIELDS, "telemetry_dataset_id", "is_demo")
    rows = conn.execute(
        f"SELECT {', '.join(columns)} FROM telemetry_readings "
        "WHERE site_code = %s AND asset_id = %s AND observed_at >= %s AND observed_at < %s ORDER BY observed_at",
        (site_code, asset_id, start, end)).fetchall()
    return [dict(zip(columns, row)) for row in rows]


def readings_range(conn: psycopg.Connection, site_code: str, asset_id: str) -> tuple[datetime | None, datetime | None]:
    """一台設備現有資料的第一筆和最後一筆時間；沒有資料時都是 None。"""
    return conn.execute("SELECT min(observed_at), max(observed_at) FROM telemetry_readings "
                        "WHERE site_code = %s AND asset_id = %s", (site_code, asset_id)).fetchone()


# ---------- 查詢 ----------

def get_analysis(fault_analysis_id: str) -> dict[str, Any] | None:
    fault_analysis_id = as_uuid(fault_analysis_id)
    if fault_analysis_id is None:
        return None
    with db.connect() as conn:
        row = conn.execute("SELECT data FROM fault_analyses WHERE fault_analysis_id = %s",
                           (fault_analysis_id,)).fetchone()
        return row[0] if row else None


def get_latest_analysis(case_id: str) -> dict[str, Any] | None:
    case_id = as_uuid(case_id)
    if case_id is None:
        return None
    with db.connect() as conn:
        row = conn.execute("SELECT data FROM fault_analyses WHERE case_id = %s "
                           "ORDER BY created_at DESC, fault_analysis_id LIMIT 1", (case_id,)).fetchone()
        return row[0] if row else None


def audit_events(case_id: str, fault_analysis_id: str) -> list[dict[str, Any]]:
    """這筆分析的稽核時間軸（建立、覆核、被擋下的操作），照寫入順序。"""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT data FROM audit_logs WHERE case_id = %s AND module = %s AND data->>'fault_analysis_id' = %s "
            "ORDER BY sequence_no", (case_id, MODULE, fault_analysis_id))
        return [row[0] for row in rows]


def reviews_from_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """覆核紀錄就是 REVIEW_ACTION 的稽核事件（只能新增，不能改）。"""
    return [
        {
            "review_id": event["review_id"],
            "fault_analysis_id": event["fault_analysis_id"],
            "model_label": event["model_label"],
            "review_label": event["review_label"],
            "review_note": event["review_note"],
            "actor_id": event["actor_id"],
            "reviewed_at": event["timestamp"],
        }
        for event in events if event["action"] == REVIEW_ACTION
    ]


def latest_review_id(conn: psycopg.Connection, case_id: str, fault_analysis_id: str) -> str | None:
    row = conn.execute(
        "SELECT data->>'review_id' FROM audit_logs WHERE case_id = %s AND module = %s AND action = %s "
        "AND data->>'fault_analysis_id' = %s ORDER BY sequence_no DESC LIMIT 1",
        (case_id, MODULE, REVIEW_ACTION, fault_analysis_id)).fetchone()
    return row[0] if row else None
