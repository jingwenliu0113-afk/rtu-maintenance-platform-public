"""
M5 工單流程 — 讀取上游結果（M1 報修、M2 證據、M3 故障分析、M4 查手冊）

第 4 步先用記憶體裡登記的上游紀錄（測試或展示前先登記）；第 8 步改成讀 M1～M4 真的資料。
引用的紀錄必須屬於同一個案件；找不到、或是別的案件的，一律回 404，
也不透露那個 ID 到底存不存在（docs/06 第 5.2 節）。
"""

import copy
import threading
from typing import Any

from app.common.errors import ApiError
from app.modules.work_order.state_machine import MODULE

RECORD_TYPES = ("intake", "evidence", "fault_analysis", "knowledge_answer")

_lock = threading.Lock()
_records: dict[tuple[str, str], dict[str, Any]] = {}


def reset() -> None:
    """清空全部上游紀錄（測試用）。"""
    with _lock:
        _records.clear()


def register(record_type: str, record_id: str, case_id: str, data: dict[str, Any], version: str) -> None:
    """登記一筆上游紀錄（第 4 步給測試和展示用；第 8 步改成讀真的資料）。"""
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


def case_of(record_type: str, record_id: str) -> str | None:
    """這筆上游紀錄屬於哪個案件；認不得就回 None（現在只認得登記過的紀錄，第 8 步改成讀真的資料）。"""
    with _lock:
        record = _records.get((record_type, record_id))
        return record["case_id"] if record else None


def get(record_type: str, record_id: str, case_id: str) -> dict[str, Any]:
    """讀一筆上游紀錄。找不到、或屬於別的案件，都回 404。"""
    with _lock:
        record = _records.get((record_type, record_id))
        if record is None or record["case_id"] != case_id:
            raise ApiError(404, "RECORD_NOT_FOUND", "找不到這筆上游紀錄", module=MODULE,
                           details={"record_type": record_type})
        return copy.deepcopy(record)
