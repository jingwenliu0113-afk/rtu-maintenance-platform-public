"""
M5 工單流程 — 展示資料（試主管頁、技師頁用）

在本機執行（資料庫要先啟動：docker compose up -d）：
    python -m app.modules.work_order.demo

每次執行新增 2 個案件，各有一張「等待主管核准」的工單草稿，
由系統 Agent 用規則版產生（跟正式流程一樣：先產生決策建議，再用建議建立草稿）：
1. 外氣風門卡住，上游資料齊全
2. 上游有問題：故障分析信心不足、報修資料缺欄位、查手冊沒有依據 → 草稿上有警告

這裡模擬 M1～M4 已經把結果送過來（第 8 步改成接真的資料）。
每次都建立新的案件，不改舊的資料（docs/06 第 4 節：展示要重跑就用新的 case_id）。
"""

from typing import Any
from uuid import uuid4

from app.common.auth import SYSTEM_AGENT
from app.modules.work_order import baseline, store

# 上游紀錄的版本（跟測試用的一樣）
VERSIONS = {"intake": "intake-v1", "fault_analysis": "rtu-fault-v1.0.0", "knowledge_answer": "rtu-kb-v1.0.0"}

SAMPLES = {
    "normal": {
        "intake": {"site_code": "TPE-01", "asset_id": "RTU-03", "asset_description": None,
                   "symptom_summary": "二樓辦公室很悶，出風口的風是熱的", "impact_level": "medium",
                   "safety_concern": False},
        "fault_analysis": {"label": "oa_damper_stuck", "confidence": 0.87, "low_confidence": False},
        "knowledge_answer": {"answer": "依核准文件，先確認外氣風門的命令與回授是否一致，再檢查致動器連桿。",
                             "answer_status": "grounded", "refusal_reason": None},
    },
    "needs_review": {
        "intake": {"site_code": "TPE-01", "asset_id": None, "asset_description": None,
                   "symptom_summary": "空調好像怪怪的", "impact_level": "unknown", "safety_concern": None},
        "fault_analysis": {"label": "incorrect_economizer_setpoint", "confidence": 0.45, "low_confidence": True},
        "knowledge_answer": {"answer": None, "answer_status": "insufficient_evidence",
                             "refusal_reason": "找不到核准文件"},
    },
}


def create_sample(kind: str) -> dict[str, Any]:
    """新增一個案件和一張等待主管核准的草稿，回傳工單內容。kind 是 SAMPLES 的其中一個。"""
    sample = SAMPLES[kind]
    case_id = str(uuid4())
    store.set_case_state(case_id, "PENDING_ANALYSIS")  # 模擬 M1～M4 已經做完
    evidence_refs = [{"type": "record", "record_type": name, "id": str(uuid4()), "version": version}
                     for name, version in VERSIONS.items()]

    suggestion = baseline.suggest(sample["intake"], sample["fault_analysis"], sample["knowledge_answer"])
    record = store.save_suggestion(case_id, suggestion, evidence_refs, baseline.RULES_VERSION, SYSTEM_AGENT,
                                   str(uuid4()))
    draft = {
        "decision_suggestion_id": record["decision_suggestion_id"],
        "title": suggestion["suggested_title"],
        "priority": suggestion["suggested_priority"],
        "description": suggestion["description"],
        "recommended_actions": suggestion["suggested_actions"],
        "safety_notes": suggestion["safety_notes"],
        "warnings": suggestion["warnings"],
        "warning_codes": suggestion["warning_codes"],
    }
    result = store.create_or_update_draft(case_id, draft, evidence_refs, SYSTEM_AGENT, str(uuid4()), str(uuid4()))
    return result["work_order"]


def create_samples() -> list[dict[str, Any]]:
    """兩種各新增一張：資料齊全的、上游有問題的。"""
    return [create_sample(kind) for kind in SAMPLES]


if __name__ == "__main__":
    for work_order in create_samples():
        warnings = f"，{len(work_order['warnings'])} 個警告" if work_order["warnings"] else ""
        print(f"已新增：{work_order['title']}（案件 {work_order['case_id'][:8]}{warnings}）")
    print("打開 http://127.0.0.1:8000/demo/supervisor/work-orders ，在上方切換成「主管 A」就看得到。")
