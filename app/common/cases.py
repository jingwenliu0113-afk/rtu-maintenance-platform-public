"""
共用案件頁 API：GET /api/v1/cases/{case_id}（docs/06 第 5.1 節「整合案件視圖」，共用／組長）

一個案件現在是什麼狀態、狀態怎麼變過來的、五個模組各有哪些紀錄，一次看完。
這裡只列編號、版本和重點欄位；各模組紀錄的完整內容，用各模組自己的查詢 API 看。
工單摘要另外帶主管與技師的備註、完工回報和結案結果（整合頁要顯示人工決策與結案結果，docs/06 第 9 節）。

誰可以看（docs/06 第 3 節）：
- 主管、稽核：全部案件，完整視圖
- 技師：只有工單指派給自己的案件，完整視圖
- 報修者：只有自己報修的案件，而且只看得到非敏感的狀態
- Demo 管理：不能看（403）
看不到的案件一律回 404，跟不存在的案件回一模一樣的內容，不洩漏 ID 存不存在；
並在那個案件的稽核紀錄留下一筆安全紀錄（誰想看、為什麼被擋），紀錄裡不寫進案件的內容（docs/06 第 5.2 節）。
"""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Depends

from app.common import audit, db
from app.common.auth import Actor, current_actor
from app.common.errors import ApiError
from app.common.schemas import SuccessEnvelope

router = APIRouter(prefix="/api/v1", tags=["共用：案件"])

VIEW_VERSION = "case-view-v1"
# 看得到案件的角色（system_agent 是 AI 的唯讀工具，不能登入）
READ_ROLES = frozenset({"supervisor", "auditor", "technician", "reporter", "system_agent"})


def _not_found() -> ApiError:
    return ApiError(404, "CASE_NOT_FOUND", "找不到這個案件")


def _plain(value: Any) -> Any:
    """資料庫的值轉成 JSON 用的：時間變成 RFC 3339 字串、UUID 變成字串。"""
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value) if isinstance(value, UUID) else value


def _rows(conn: psycopg.Connection, sql: str, case_id: str) -> list[dict[str, Any]]:
    """查一個案件的紀錄，每一列變成 {欄位: 值}。"""
    cursor = conn.execute(sql, (case_id,))
    names = [column.name for column in cursor.description]
    return [{name: _plain(value) for name, value in zip(names, row)} for row in cursor.fetchall()]


def _denied_reason(conn: psycopg.Connection, actor: Actor, case: dict[str, Any]) -> str | None:
    """這個人看不看得到這個案件：看得到回 None，看不到回原因（只寫進稽核紀錄，不回給使用者）。"""
    if actor.role == "reporter" and case["reporter_id"] != actor.actor_id:
        return "NOT_CASE_REPORTER"
    if actor.role == "technician":
        assigned = conn.execute("SELECT data->>'assignee_id' FROM work_orders WHERE case_id = %s",
                                (case["case_id"],)).fetchone()
        if not assigned or assigned[0] != actor.actor_id:
            return "NOT_ASSIGNED"
    return None


def _full_view(conn: psycopg.Connection, case: dict[str, Any]) -> dict[str, Any]:
    """完整視圖：案件、狀態歷程、M1～M5 各有哪些紀錄。證據的檔案位置不回傳。"""
    case_id = case["case_id"]
    work_order = _rows(conn, "SELECT work_order_id, version, created_by, data->>'title' AS title, "
                             "data->>'priority' AS priority, data->>'assignee_id' AS assignee_id, "
                             "COALESCE(data->'warnings', '[]'::jsonb) AS warnings, "
                             "COALESCE(data->'notes', '[]'::jsonb) AS notes, data->'completion' AS completion, "
                             "data->'verification' AS verification, created_at, updated_at "
                             "FROM work_orders WHERE case_id = %s", case_id)
    return {
        "case": case,
        "state_transitions": _rows(conn, "SELECT from_state, to_state, action, actor_id, role, created_at "
                                         "FROM state_transitions WHERE case_id = %s ORDER BY created_at", case_id),
        "intake": _rows(conn, "SELECT case_input_id, version, created_at FROM case_inputs "
                              "WHERE case_id = %s ORDER BY created_at", case_id),
        "evidence": _rows(conn, "SELECT evidence_id, content_type, sha256, created_by, created_at FROM evidence "
                                "WHERE case_id = %s ORDER BY created_at", case_id),
        "ocr_results": _rows(conn, "SELECT ocr_result_id, evidence_id, model_version, review_status, created_at "
                                   "FROM ocr_results WHERE case_id = %s ORDER BY created_at", case_id),
        "fault_analyses": _rows(conn, "SELECT fault_analysis_id, label, confidence, low_confidence, model_version, "
                                      "created_at FROM fault_analyses WHERE case_id = %s ORDER BY created_at",
                                case_id),
        "knowledge_answers": _rows(conn, "SELECT knowledge_answer_id, answer_status, refusal_reason, model_version, "
                                         "index_version, created_at FROM knowledge_answers "
                                         "WHERE case_id = %s ORDER BY created_at", case_id),
        "citations": _rows(conn, "SELECT citation_id, knowledge_answer_id, document_id, page, section, created_at "
                                 "FROM citations WHERE case_id = %s ORDER BY created_at", case_id),
        "work_order": work_order[0] if work_order else None,
    }


def _write_security_rejection(case_id: str, actor: Actor, reason: str) -> None:
    """另外開一個交易，在那個案件的稽核紀錄留下「誰想看、為什麼被擋」；案件狀態不變。"""
    request_id = str(uuid4())
    with db.connect() as conn, conn.transaction():
        state = conn.execute("SELECT state FROM cases WHERE case_id = %s FOR UPDATE", (case_id,)).fetchone()[0]
        snapshot = {"case_state": state}
        event = audit.new_event(case_id, "security_rejection", actor, snapshot, snapshot, request_id,
                                work_order_id=None, attempted_action="read_case", reason=reason)
        audit.append(conn, "common", event)


def list_recent(limit: int = 20) -> list[dict[str, Any]]:
    """最近有變動的案件（整合頁的清單用；只給看得到全部案件的主管、稽核）。"""
    with db.connect() as conn:
        cursor = conn.execute("SELECT case_id, state, site_code, reporter_id, created_at, updated_at FROM cases "
                              "ORDER BY updated_at DESC LIMIT %s", (limit,))
        names = [column.name for column in cursor.description]
        return [{name: _plain(value) for name, value in zip(names, row)} for row in cursor.fetchall()]


def get_case_view(case_id: str, actor: Actor) -> dict[str, Any]:
    """整合案件視圖。看不到的案件回 404（ApiError），角色不能看案件回 403。"""
    if actor.role not in READ_ROLES:
        raise ApiError(403, "FORBIDDEN", "這個角色不能查看案件")
    try:
        case_id = str(UUID(case_id))
    except ValueError:
        raise _not_found() from None

    with db.connect() as conn:
        found = _rows(conn, "SELECT case_id, case_code, state, reporter_id, site_code, version, created_at, updated_at "
                            "FROM cases WHERE case_id = %s", case_id)
        if not found:
            raise _not_found()
        case = found[0]
        reason = _denied_reason(conn, actor, case)
        if reason is None:
            if actor.role == "reporter":  # 報修者只看得到非敏感的狀態
                return {"case": {name: case[name] for name in ("case_id", "state", "created_at", "updated_at")}}
            return _full_view(conn, case)
    _write_security_rejection(case_id, actor, reason)
    raise _not_found()


@router.get("/cases/{case_id}", response_model=SuccessEnvelope)
def read_case(case_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """整合案件視圖：案件狀態、狀態歷程、五個模組各有哪些紀錄。看不到的案件回 404。"""
    return SuccessEnvelope(
        case_id=case_id,
        module="common",
        status="success",
        data=get_case_view(case_id, actor),
        needs_human_review=False,
        model_version=VIEW_VERSION,
    )
