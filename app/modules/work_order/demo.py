"""
M5 工單流程 — 展示資料（試主管頁、技師頁用）

在本機執行（資料庫要先啟動：docker compose up -d）：
    python -m app.modules.work_order.demo          # 規則版產生草稿
    python -m app.modules.work_order.demo --ai     # AI 版（要先開 Ollama；沒開就自動改用固定模板）

每次執行新增 2 個案件，各有一張「等待主管核准」的工單草稿，
由系統 Agent 產生（跟正式流程一樣：先產生決策建議，再用建議建立草稿）：
1. 外氣風門卡住，上游資料齊全
2. 上游有問題：故障分析信心不足、報修資料缺欄位、查手冊沒有依據 → 草稿上有警告

這裡模擬 M1、M3、M4 已經把結果存進共用資料表（case_inputs、fault_analyses、knowledge_answers，
欄位跟各模組自己存的一樣）：工單引用的紀錄要查得到、屬於這個案件，主管才核准得了。
每次都建立新的案件，不改舊的資料（docs/06 第 4 節：展示要重跑就用新的 case_id）。
"""

import sys
from typing import Any
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.common import db
from app.common.auth import SYSTEM_AGENT
from app.modules.work_order import agent, router, store

# 上游紀錄的版本（跟測試用的一樣）
VERSIONS = {"intake": "intake-v1", "fault_analysis": "rtu-fault-v1.0.0", "knowledge_answer": "rtu-kb-v1.0.0"}

SAMPLES = {
    "normal": {
        "intake": {"site_code": "TPE-01", "asset_id": "RTU-03", "asset_description": None,
                   "symptom_summary": "二樓辦公室很悶，出風口的風是熱的", "impact_level": "medium",
                   "safety_concern": False},
        "fault_analysis": {"label": "oa_damper_stuck", "confidence": 0.87, "low_confidence": False},
        "knowledge_answer": {"query": "外氣風門卡住時，依手冊要檢查哪些項目？",
                             "answer": "依核准文件，先確認外氣風門的命令與回授是否一致，再檢查致動器連桿。",
                             "answer_status": "grounded", "refusal_reason": None},
    },
    "needs_review": {
        "intake": {"site_code": "TPE-01", "asset_id": None, "asset_description": None,
                   "symptom_summary": "空調好像怪怪的", "impact_level": "unknown", "safety_concern": None},
        "fault_analysis": {"label": "incorrect_economizer_setpoint", "confidence": 0.45, "low_confidence": True},
        "knowledge_answer": {"query": "空調送風不正常時，手冊有寫要先檢查什麼嗎？", "answer": None,
                             "answer_status": "insufficient_evidence", "refusal_reason": "找不到核准文件"},
    },
}


def _save_upstream(case_id: str, records: dict[str, dict[str, Any]]) -> None:
    """把模擬的 M1、M3、M4 結果寫進共用資料表；版本跟 VERSIONS 一樣，讀回來（upstream.py）才對得上。"""
    intake, fault, answer = records["intake"], records["fault_analysis"], records["knowledge_answer"]
    with db.connect() as conn, conn.transaction():
        conn.execute("INSERT INTO case_inputs (case_input_id, case_id, version, data) VALUES (%s, %s, 1, %s)",
                     (intake["id"], case_id, Jsonb(intake["data"])))
        analysis = {"fault_analysis_id": fault["id"], "case_id": case_id, **fault["data"],
                    "model_version": fault["version"], "status": "success"}
        conn.execute("INSERT INTO fault_analyses (fault_analysis_id, case_id, label, confidence, low_confidence, "
                     "model_version, data) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                     (fault["id"], case_id, analysis["label"], analysis["confidence"], analysis["low_confidence"],
                      fault["version"], Jsonb(analysis)))
        conn.execute("INSERT INTO knowledge_answers (knowledge_answer_id, case_id, query, answer, answer_status, "
                     "refusal_reason, model_version, index_version, data) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                     (answer["id"], case_id, answer["data"]["query"], answer["data"]["answer"],
                      answer["data"]["answer_status"], answer["data"]["refusal_reason"], "keyword-baseline-v1",
                      answer["version"], Jsonb({"method": "baseline", "evidence": []})))


def create_sample(kind: str, method: str = "rule_baseline") -> dict[str, Any]:
    """
    新增一個案件和一張等待主管核准的草稿，回傳工單內容。kind 是 SAMPLES 的其中一個。
    method：rule_baseline（規則版）或 llm（AI 版，模型不能用時自動改用固定模板）。
    """
    sample = SAMPLES[kind]
    case_id = str(uuid4())
    store.set_case_state(case_id, "PENDING_ANALYSIS")  # 模擬 M1～M4 已經做完
    records = {name: {"record_type": name, "id": str(uuid4()), "version": version, "data": sample[name]}
               for name, version in VERSIONS.items()}
    _save_upstream(case_id, records)
    evidence_refs = [{"type": "record", "record_type": name, "id": record["id"], "version": record["version"]}
                     for name, record in records.items()]

    suggestion = agent.suggest(records["intake"], records["fault_analysis"], records["knowledge_answer"],
                               method=method)
    record = store.save_suggestion(case_id, suggestion, evidence_refs, suggestion["model_version"], SYSTEM_AGENT,
                                   str(uuid4()))
    draft = {
        "decision_suggestion_id": record["decision_suggestion_id"],
        "title": suggestion["suggested_title"],
        "priority": suggestion["suggested_priority"],
        "description": suggestion["description"],
        "recommended_actions": suggestion["suggested_actions"],
        "safety_notes": suggestion["safety_notes"],
    }
    origin = router.apply_suggestion(draft, suggestion)  # 警告和草稿來源：跟透過 API 建立的一樣
    result = store.create_or_update_draft(case_id, draft, evidence_refs, SYSTEM_AGENT, str(uuid4()), str(uuid4()),
                                          origin=origin)
    return result["work_order"]


def create_samples(method: str = "rule_baseline") -> list[dict[str, Any]]:
    """兩種各新增一張：資料齊全的、上游有問題的。"""
    return [create_sample(kind, method) for kind in SAMPLES]


if __name__ == "__main__":
    for work_order in create_samples("llm" if "--ai" in sys.argv[1:] else "rule_baseline"):
        warnings = f"，{len(work_order['warnings'])} 個警告" if work_order["warnings"] else ""
        origin = work_order["origin"]
        source = "固定模板（AI 沒有用上）" if origin["fallback_used"] else ("AI" if origin["method"] == "llm" else "規則版")
        print(f"已新增：{work_order['title']}（案件 {work_order['case_id'][:8]}，{source}{warnings}）")
    print("打開 http://127.0.0.1:8000/demo/supervisor/work-orders ，在上方切換成「主管 A」就看得到。")
