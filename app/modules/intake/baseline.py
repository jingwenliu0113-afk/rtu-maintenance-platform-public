"""
固定順序 baseline（對照組，docs/01 第 7.1 節第 2 點）：不做任何抽取、不看訊息內容，
照固定順序把第 4.2 節的必填欄位全部問一遍，像紙本表單。

它只用來在評估時算追問次數，不接 API。報告要寫明對照組是「固定順序全部問一遍」，
不是另一套比較聰明的方法。

紙本表單每一格填的就是那個欄位的值，所以它的欄位一定對；要比的只有「問了幾次」：
規則版要比它少至少 25%（docs/01 第 9 節「追問效率」）。
"""

from collections.abc import Callable
from typing import Any

from app.modules.intake.draft import QUESTIONS, SCHEMA_VERSION

BASELINE_VERSION = "fixed-order-baseline-v1"

# 紙本表單的順序：地點 → 設備 → 症狀 → 時間 → 影響 → 安全
FIXED_ORDER = ("site_code", "asset_id", "symptom_summary", "observed_at", "impact_level", "safety_concern")


def questions() -> list[dict[str, str]]:
    """固定的題目清單。不管使用者第一句講了什麼，都是這幾題。"""
    return [{"field": name, "question": QUESTIONS[name]} for name in FIXED_ORDER]


def run(answer: Callable[[str], Any], reporter_id: str) -> dict[str, Any]:
    """
    照順序問完全部欄位。answer(field) 是填表人對那一格的回答（評估時由模擬報修人照標準答案回答）。
    回傳的 fields 格式跟規則版一樣（docs/01 第 4.2 節），另外附上問了幾題。
    """
    fields: dict[str, Any] = {
        "site_code": None, "asset_id": None, "asset_description": None, "symptom_summary": None,
        "observed_at": None, "observed_at_unknown": True, "impact_level": None, "safety_concern": None,
        "evidence_ids": [], "reporter_id": reporter_id,
    }
    transcript = []
    for item in questions():
        value = answer(item["field"])
        transcript.append({**item, "answer": value})
        fields[item["field"]] = value
    fields["observed_at_unknown"] = fields["observed_at"] is None
    return {
        "schema_version": SCHEMA_VERSION,
        "model_version": BASELINE_VERSION,
        "fields": fields,
        "questions_asked": len(transcript),
        "transcript": transcript,
    }
