"""
M5 工單流程 — 讀取上游結果（M1 報修、M2 證據、M3 故障分析、M4 查手冊）

先找記憶體裡登記的紀錄（第 4 步起給測試和展示用）；沒有登記的，到共用資料表找真的（第 8 步）：
M1 case_inputs、M2 照片的 view evidence_current（#85）、M3 fault_analyses、M4 knowledge_answers。
引用的紀錄必須屬於同一個案件；找不到、或是別的案件的，一律回 404，
也不透露那個 ID 到底存不存在（docs/06 第 5.2 節）。
"""

import copy
import threading
from typing import Any
from uuid import UUID

from app.common import db
from app.common.errors import ApiError
from app.modules.work_order.state_machine import MODULE

RECORD_TYPES = ("intake", "evidence", "fault_analysis", "knowledge_answer")

# 真的紀錄在共用資料表的哪裡：(資料表, ID 欄位, 版本, 內容)。版本：M1 用報修的版本號、M3 用模型版本、M4 用索引版本、
# M2 用照片的修訂版號（重新辨識、人工覆核都會加一，組長 10/11）；evidence_current 的 data 分開放模型原始結果和人工有效值。
# M4 的回答、回答狀態和拒答原因存在欄位裡，一起放進內容（M5 的規則版和 AI 版都看 answer_status）。
_TABLES = {
    "intake": ("case_inputs", "case_input_id", "'intake-v' || version", "data"),
    "evidence": ("evidence_current", "evidence_id", "'evidence-v' || revision", "data"),
    "fault_analysis": ("fault_analyses", "fault_analysis_id", "model_version", "data"),
    "knowledge_answer": ("knowledge_answers", "knowledge_answer_id", "coalesce(index_version, model_version)",
                         "data || jsonb_build_object('query', query, 'answer', answer, "
                         "'answer_status', answer_status, 'refusal_reason', refusal_reason)"),
}

# 會改版的紀錄（建議當時引用的版本可能已經過期）：
# - M1 報修資料：報修者補交、再送出，同一筆 case_inputs 的 version 加一（組長 10/12 複查 #86）
# - M2 照片：每次重新辨識、人工覆核，修訂版號都會加一
# (資料表, ID 欄位, 版本)：在建草稿、核准的交易裡讀原始資料表並鎖住（FOR SHARE），交易結束前 M1、M2 改不了版本。
# M1、M2 改版前都先鎖案件，M5 也是先鎖案件再鎖這些紀錄，順序一樣。
MUTABLE = {
    "intake": ("case_inputs", "case_input_id", "'intake-v' || version"),
    "evidence": ("evidence", "evidence_id", "'evidence-v' || revision"),
}

_lock = threading.Lock()
_records: dict[tuple[str, str], dict[str, Any]] = {}


def reset() -> None:
    """清空全部登記的上游紀錄（測試用）。"""
    with _lock:
        _records.clear()


def register(record_type: str, record_id: str, case_id: str, data: dict[str, Any], version: str) -> None:
    """登記一筆上游紀錄（測試和展示用；沒有登記的紀錄會到共用資料表找真的）。"""
    if record_type not in RECORD_TYPES:
        raise ValueError(f"不認得的上游紀錄類型：{record_type}")
    with _lock:
        _records[(record_type, record_id)] = {
            "record_type": record_type,
            "id": record_id,
            "case_id": case_id,
            "version": version,
            "data": copy.deepcopy(data),
        }


def _uuid(value: str) -> str | None:
    """標準寫法的 UUID；不是 UUID 就回 None（不會拿去查資料庫）。"""
    try:
        return str(UUID(str(value)))
    except ValueError:
        return None


def _select(record_type: str, where: str) -> str:
    table, id_column, version, data = _TABLES[record_type]
    return (f"SELECT {id_column}::text, case_id::text, {version}, {data} FROM {table} "
            f"WHERE {where} ORDER BY created_at DESC, {id_column}")


def _as_record(record_type: str, row: tuple) -> dict[str, Any]:
    record_id, case_id, version, data = row
    return {"record_type": record_type, "id": record_id, "case_id": case_id, "version": version, "data": data}


def _find(record_type: str, record_id: str) -> dict[str, Any] | None:
    """先找登記的紀錄，再找共用資料表裡真的紀錄；都沒有就回 None。"""
    with _lock:
        record = _records.get((record_type, record_id))
    if record is not None:
        return copy.deepcopy(record)
    record_id = _uuid(record_id)
    if record_type not in _TABLES or record_id is None:
        return None
    with db.connect() as conn:
        row = conn.execute(_select(record_type, f"{_TABLES[record_type][1]} = %s"), (record_id,)).fetchone()
    return _as_record(record_type, row) if row else None


def same_case(a: str, b: str) -> bool:
    """兩個案件編號是不是同一個（UUID 大小寫、寫法不同也算同一個）。"""
    return (_uuid(a) or a) == (_uuid(b) or b)


def case_of(record_type: str, record_id: str) -> str | None:
    """這筆上游紀錄屬於哪個案件；找不到就回 None。"""
    record = _find(record_type, record_id)
    return record["case_id"] if record else None


def get(record_type: str, record_id: str, case_id: str) -> dict[str, Any]:
    """讀一筆上游紀錄。找不到、或屬於別的案件，都回 404。"""
    record = _find(record_type, record_id)
    if record is None or not same_case(record["case_id"], case_id):
        raise ApiError(404, "RECORD_NOT_FOUND", "找不到這筆上游紀錄", module=MODULE,
                       details={"record_type": record_type})
    return record


def list_for_case(record_type: str, case_id: str) -> list[dict[str, Any]]:
    """這個案件的某一種上游紀錄（交接時列出 M1 報修、M4 回答）：真的紀錄最新的在前面，再加上登記過的。"""
    with _lock:
        registered = [copy.deepcopy(record) for (kind, _), record in _records.items()
                      if kind == record_type and same_case(record["case_id"], case_id)]
    case_id = _uuid(case_id)
    if record_type not in _TABLES or case_id is None:
        return registered
    with db.connect() as conn:
        rows = conn.execute(_select(record_type, "case_id = %s"), (case_id,)).fetchall()
    return [_as_record(record_type, row) for row in rows] + registered


def locked_version(conn: Any, record_type: str, record_id: str) -> str | None:
    """
    在呼叫者的交易裡讀這筆紀錄「現在」的版本，並鎖住到交易結束（FOR SHARE：M2 要改修訂版號得等這個交易做完）。
    只給會改版的紀錄（MUTABLE）用；登記的假紀錄回登記時的版本；找不到回 None。
    """
    with _lock:
        record = _records.get((record_type, record_id))
    if record is not None:
        return record["version"]
    table, id_column, version = MUTABLE[record_type]
    record_uuid = _uuid(record_id)
    if record_uuid is None:
        return None
    row = conn.execute(f"SELECT {version} FROM {table} WHERE {id_column} = %s FOR SHARE", (record_uuid,)).fetchone()
    return row[0] if row else None

