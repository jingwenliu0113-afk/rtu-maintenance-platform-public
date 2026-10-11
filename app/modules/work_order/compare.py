"""
M5 工單流程 — 規則版和 AI 版的比較（docs/05 第 7、9 節；tasks/M5 第 7 步第 3 點）

用同一批案件（情境檔 development 的端到端情境；不碰 holdout 鎖定測試，
「模型壞掉」是模擬出來的，不放進比較），每個案件兩種方法各跑一次，比較：
- 需要人工補的欄位數、草稿完成時間、需要人工修改的欄位比例（替代指標）、失敗率（AI 改用固定模板）
每個指標的定義和限制寫在結果裡（DEFINITIONS、LIMITATIONS）。

在正式 Mac 上執行（要先開 Ollama：sh evaluation/llm_bakeoff/serve_ollama_local.sh）：
    python -m app.modules.work_order.compare
結果存在 app/modules/work_order/comparison/（一次一個 JSON 檔）。不需要資料庫。
"""

import json
import math
import platform
import re
import statistics
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.common import llm
from app.modules.work_order import agent, baseline, store

SCENARIOS_FILE = Path(__file__).resolve().parents[3] / "data_factory/releases/draft-v001/m5/scenarios.jsonl"
OUTPUT_DIR = Path(__file__).resolve().parent / "comparison"
METHODS = ("rule_baseline", "llm")
VERSIONS = {"intake": "intake-v1", "fault_analysis": "rtu-fault-v1.0.0", "knowledge_answer": "rtu-kb-v1.0.0"}
FAULT_LABELS = ("normal", "oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias")

DEFINITIONS = {
    "fields_to_complete": "需要人工補的欄位數：上游缺、要主管補的欄位（fields_to_complete），加上「建議處置是空的」算 1 個。",
    "draft_ms": "草稿完成時間：從呼叫 agent.suggest 到拿到建議（毫秒，記到小數第 3 位）。AI 版包含呼叫模型和修復重試；"
                "不含網頁、資料庫。"
                "p95 用 nearest-rank。",
    "fields_needing_edit_ratio": f"需要人工修改的欄位比例（替代指標）：{len(store.EDITABLE_FIELDS)} 個可編輯欄位裡，"
                                 "依規則一定要主管修改的（說明裡有「（缺，待補）」、建議處置是空的）占多少。"
                                 "不是主管真的修改紀錄；真的比例在第 8 步用主管實際的修改（draft_history）計算。",
    "fallback_rate": "失敗率：AI 版最後改用固定模板（fallback）的比例。",
    "first_try_ok_rate": "AI 版第一次就合格（不用修復重試）的比例。",
}
LIMITATIONS = [
    "案件只有情境檔 development 的端到端情境；同一種 condition 的上游內容一樣（只有紀錄 ID 不同），不是獨立樣本。",
    "上游結果是依 condition 產生的合成資料，不是 M1～M4 真的輸出；第 8 步接上真的資料後要重跑。",
    "合成的查手冊答案只有一句有引用的處置（SAMPLE_M4_ANSWER）：AI 版只能照抄這句當處置，所以還不能用這次的結果評斷 AI 版寫的內容好不好。",
    "「需要人工修改」是依規則判斷的替代指標，不代表主管實際會改多少。",
    "只代表這台 Mac、目前的模型和提示詞版本；不能換算成企業的省時或成本（docs/05 第 9 節）。",
]


# ---------- 案件 ----------

def comparison_cases() -> list[dict[str, Any]]:
    """比較用的案件：development 的端到端情境，不含模擬的「模型壞掉」。"""
    rows = [json.loads(line) for line in SCENARIOS_FILE.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [row for row in rows if row["scenario_type"] == "end_to_end" and row["split"] == "development"
            and row.get("condition") != "model_unavailable"]


# 合成的查手冊答案：一句有引用的處置（M5 只從 M4 答案裡挑處置句，見 agent.knowledge_actions）
SAMPLE_M4_ANSWER = "確認設備目前的運轉狀態與警報紀錄 [C1]。"


def m4_ai_answer(answer: str, scores: dict[str, float] | None = None, auto_cited: dict[str, str] | None = None,
                 support_checked: bool = True) -> dict[str, Any]:
    """
    合成的 M4 AI 版（rag）查手冊回答，欄位跟 app/modules/knowledge/rag.answer 存的一樣（answer_status 是 grounded）：
    - validation.support_scores：模型自己標了引用的句子，引用的原文支持這句的分數；scores 沒給的句子是 0.9
    - validation.auto_cited：模型沒標、系統依原文補上引用的句子（auto_cited：句子 → 補上的引用編號）
    - support_checked=False：reranker 不能用，沒有核對原文支不支持
    support_min_score 0.02 跟 M4 的 SUPPORT_MIN_SCORE 一樣。
    """
    auto_cited = auto_cited or {}
    sentences = [piece.strip() for piece in re.split(r"(?<=[。；])", answer) if piece.strip()]
    return {
        "method": "rag", "answer": answer, "answer_status": "grounded", "refusal_reason": None,
        "supported_actions": [],
        "validation": {
            "passed": True, "support_checked": support_checked, "support_min_score": 0.02,
            "support_scores": [{"sentence": sentence, "score": (scores or {}).get(sentence, 0.9)}
                               for sentence in sentences if sentence not in auto_cited] if support_checked else [],
            "auto_cited": [{"sentence": sentence, "citation_id": citation_id, "score": 0.8}
                           for sentence, citation_id in auto_cited.items()] if support_checked else [],
        },
    }


def upstream_for(condition: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """情境的 condition → M1 報修、M3 故障分析、M4 查手冊的結果（跟 test_scenarios.py 的解讀一樣）。"""
    intake = {"site_code": "TPE-01", "asset_id": "RTU-03", "asset_description": None,
              "symptom_summary": "出風口的風不冷", "impact_level": "medium", "safety_concern": False}
    fault = {"label": "normal", "confidence": 0.9, "low_confidence": False}
    knowledge = m4_ai_answer(SAMPLE_M4_ANSWER)
    if condition in FAULT_LABELS:
        fault["label"] = condition
    if condition == "low_confidence":
        fault = {"label": "oa_damper_stuck", "confidence": 0.45, "low_confidence": True}
    if condition == "missing_data":
        intake["asset_id"] = None
    if condition == "rag_insufficient_evidence":
        knowledge = {"answer": None, "answer_status": "insufficient_evidence", "refusal_reason": "找不到核准文件"}
    return intake, fault, knowledge


def _records(condition: str) -> tuple[dict[str, Any], ...]:
    return tuple({"record_type": name, "id": str(uuid4()), "version": VERSIONS[name], "data": data}
                 for name, data in zip(VERSIONS, upstream_for(condition)))


# ---------- 指標 ----------

def count_fields_to_complete(suggestion: dict[str, Any]) -> int:
    """需要人工補的欄位數：上游缺的欄位，加上建議處置是空的。"""
    return len(suggestion.get("fields_to_complete") or []) + (0 if suggestion["suggested_actions"] else 1)


def fields_needing_edit(suggestion: dict[str, Any]) -> list[str]:
    """依規則一定要主管修改的欄位（替代指標）。"""
    fields = []
    if baseline.MISSING in suggestion.get("description", ""):
        fields.append("description")
    if not suggestion["suggested_actions"]:
        fields.append("recommended_actions")
    return fields


def measure(case: dict[str, Any], method: str) -> dict[str, Any]:
    """用一種方法跑一個案件，記下結果和指標。"""
    intake, fault, knowledge = _records(case["condition"])
    started = time.perf_counter()
    suggestion = agent.suggest(intake, fault, knowledge, method=method)
    draft_ms = round((time.perf_counter() - started) * 1000, 3)
    trace = suggestion.get("agent_trace") or []
    return {
        "method": suggestion["method"],
        "fallback_used": suggestion["fallback_used"],
        "model_version": suggestion["model_version"],
        "draft_ms": draft_ms,
        "fields_to_complete": count_fields_to_complete(suggestion),
        "fields_needing_edit": fields_needing_edit(suggestion),
        "suggested_title": suggestion["suggested_title"],
        "suggested_priority": suggestion["suggested_priority"],
        "suggested_actions": suggestion["suggested_actions"],
        "warning_codes": suggestion["warning_codes"],
        "attempts": len(trace),
        "first_try_ok": bool(trace) and not trace[0]["error"] and not trace[0]["problems"],
        "agent_trace": trace,
    }


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    methods = {}
    for method in METHODS:
        results = [row["results"][method] for row in rows]
        times = [result["draft_ms"] for result in results]
        summary = {
            "fields_to_complete_total": sum(result["fields_to_complete"] for result in results),
            "fields_to_complete_mean": round(statistics.mean(result["fields_to_complete"] for result in results), 2),
            "draft_ms_p50": round(statistics.median(times), 3),
            "draft_ms_p95": _p95(times),
            "draft_ms_max": max(times),
            "fields_needing_edit_ratio": round(sum(len(result["fields_needing_edit"]) for result in results)
                                               / (len(results) * len(store.EDITABLE_FIELDS)), 3),
            "fallback_rate": round(sum(result["fallback_used"] for result in results) / len(results), 3),
        }
        if method == "llm":
            summary["first_try_ok_rate"] = round(sum(result["first_try_ok"] for result in results) / len(results), 3)
            summary["repaired_then_ok"] = sum(result["method"] == "llm" and not result["first_try_ok"]
                                              for result in results)
        methods[method] = summary
    return {"sample_size": len(rows), "distinct_conditions": len({row["condition"] for row in rows}),
            "methods": methods}


def collect_environment(check_ollama: bool = False) -> dict[str, Any]:
    """執行環境：硬體、系統、模型與提示詞版本（docs/05 第 9 節：省時說法要附硬體與限制）。"""
    info: dict[str, Any] = {"model_version": llm.MODEL_VERSION, "prompt_version": agent.PROMPT_VERSION,
                            "python": platform.python_version(), "platform": platform.platform()}
    for key, name in (("mac_model", "hw.model"), ("chip", "machdep.cpu.brand_string"), ("memory_bytes", "hw.memsize")):
        try:
            info[key] = subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            info[key] = None
    if check_ollama:
        try:
            info["ollama_version"] = llm.OllamaTransport().get("/api/version", 2).get("version")
        except llm.LLMUnavailable:
            info["ollama_version"] = "unavailable"
    return info


def run(cases: list[dict[str, Any]], environment: dict[str, Any] | None = None) -> dict[str, Any]:
    """每個案件兩種方法各跑一次，回傳完整結果（逐案＋摘要＋定義＋限制＋環境）。"""
    rows = [{"scenario_id": case["scenario_id"], "condition": case["condition"],
             "results": {method: measure(case, method) for method in METHODS}} for case in cases]
    return {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "environment": environment or collect_environment(),
        "definitions": DEFINITIONS,
        "limitations": LIMITATIONS,
        "summary": summarize(rows),
        "cases": rows,
    }


def main() -> None:
    report = run(comparison_cases(), collect_environment(check_ollama=True))
    OUTPUT_DIR.mkdir(exist_ok=True)
    path = OUTPUT_DIR / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_baseline_vs_ai.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = report["summary"]
    print(f"案件數：{summary['sample_size']}（{summary['distinct_conditions']} 種 condition）")
    for method, numbers in summary["methods"].items():
        print(f"{method}: {json.dumps(numbers, ensure_ascii=False)}")
    print(f"完整結果：{path}")


if __name__ == "__main__":
    main()
