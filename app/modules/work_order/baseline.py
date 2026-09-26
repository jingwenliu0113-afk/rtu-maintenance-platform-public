"""
M5 工單流程 — 規則版（非 AI baseline，docs/05 第 7、10 節）

用固定的規則表，從上游結果產生工單建議（不用 AI）：
- 故障類別（M3）決定標題、優先級、檢查清單
- 故障分析信心不足：加警告，優先級不往下調（至少 medium）
- 報修人說有安全疑慮（M1）：critical；影響程度 high：至少 high
- 上游資料缺漏：標出要人工補的欄位，不自己補值
- 查手冊（M4）沒有足夠依據：加警告，不寫手冊內容，只列規則表的通用檢查項目

第 7 步做 AI 版時，這裡算出的優先級是「安全下限」：AI 建議的優先級不能比它低。
檢查清單是規則版的通用項目，不代表原廠核准的維修步驟，一律要主管確認。
"""

from typing import Any

RULES_VERSION = "rule-baseline-v1"

PRIORITY_ORDER = ("low", "medium", "high", "critical")

# 規則表：故障類別 → 中文名稱、標題、優先級、檢查清單（類別照 docs/03）
FAULT_RULES: dict[str, dict[str, Any]] = {
    "oa_damper_stuck": {
        "name": "外氣風門卡住",
        "title": "檢查 RTU 外氣風門作動",
        "priority": "high",
        "checklist": [
            "確認外氣風門的命令和回授是否一致",
            "檢查致動器連桿與機械阻塞",
            "手動操作風門，確認可以全開、全關",
            "修復後確認混合風溫度恢復正常",
        ],
    },
    "incorrect_economizer_setpoint": {
        "name": "Economizer／控制設定異常",
        "title": "檢查 RTU economizer 設定",
        "priority": "medium",
        "checklist": [
            "核對 economizer 的切換設定點與排程",
            "確認外氣溫度感測值合理",
            "修正設定後，觀察一個完整運轉週期",
        ],
    },
    "supply_air_temperature_sensor_bias": {
        "name": "送風溫度感測器偏移",
        "title": "檢查 RTU 送風溫度感測器",
        "priority": "medium",
        "checklist": [
            "用校正過的溫度計比對送風溫度",
            "檢查感測器的安裝位置與接線",
            "偏差超過容許值時，校正或更換感測器",
        ],
    },
    "normal": {
        "name": "未發現異常",
        "title": "RTU 例行檢查（故障分析未發現異常）",
        "priority": "low",
        "checklist": [
            "確認設備目前的運轉狀態與警報紀錄",
            "跟報修人確認症狀是否還在",
        ],
    },
}

# 故障分析沒有結果時用的通用清單
GENERAL_CHECKLIST = [
    "確認設備目前的運轉狀態與警報紀錄",
    "跟報修人確認症狀，補齊缺少的資料",
    "由主管判斷故障類別後，再決定維修項目",
]

# 每張工單都有的安全提醒
SAFETY_NOTES = ["依現場 SOP 隔離電源、上鎖掛牌後再檢查"]

# 警告：代碼給程式判斷，訊息給人看
WARNING_MESSAGES = {
    "safety_concern": "報修人回報有安全疑慮：請優先處理，到場先確認現場安全",
    "low_confidence": "故障分析信心不足：需要主管確認，不能當成已確認的故障",
    "missing_upstream_data": "上游資料不完整：已標出要補的欄位，沒有自行補值",
    "knowledge_insufficient": "查手冊沒有足夠依據：只列通用檢查項目，不可自行編寫維修步驟",
}

MISSING = "（缺，待補）"


def at_least(priority: str, floor: str) -> str:
    """優先級至少要到 floor（例如 at_least("low", "high") → "high"）。AI 版也用它把規則版當安全下限。"""
    return max(priority, floor, key=PRIORITY_ORDER.index)


def _missing_intake_fields(intake: dict[str, Any]) -> list[str]:
    """M1 報修資料裡，工單一定要有、但現在缺的欄位（docs/01 第 4.2 節）。"""
    missing = [name for name in ("site_code", "symptom_summary") if not intake.get(name)]
    if not intake.get("asset_id") and not intake.get("asset_description"):
        missing.append("asset_id")
    if intake.get("impact_level") in (None, "unknown"):
        missing.append("impact_level")
    if intake.get("safety_concern") is None:
        missing.append("safety_concern")
    return missing


def suggest(intake: dict[str, Any] | None, fault_analysis: dict[str, Any] | None,
            knowledge_answer: dict[str, Any] | None) -> dict[str, Any]:
    """依規則表產生工單建議。上游缺的東西只標出來，不猜。"""
    intake = intake or {}
    fault_analysis = fault_analysis or {}
    knowledge_answer = knowledge_answer or {}
    warning_codes: list[str] = []
    fields_to_complete = _missing_intake_fields(intake)

    rule = FAULT_RULES.get(fault_analysis.get("label") or "")
    if rule:
        title, priority, checklist = rule["title"], rule["priority"], list(rule["checklist"])
    else:
        title, priority, checklist = "RTU 異常待確認（故障分析沒有結果）", "medium", list(GENERAL_CHECKLIST)
        fields_to_complete.append("fault_label")

    if fault_analysis.get("low_confidence"):
        warning_codes.append("low_confidence")
        priority = at_least(priority, "medium")
    if intake.get("impact_level") == "high":
        priority = at_least(priority, "high")
    if intake.get("safety_concern") is True:
        warning_codes.insert(0, "safety_concern")
        priority = "critical"
    if fields_to_complete:
        warning_codes.append("missing_upstream_data")

    grounded = knowledge_answer.get("answer_status") == "grounded"
    if not grounded:
        warning_codes.append("knowledge_insufficient")

    # 固定表單：上游欄位直接帶入，缺的就寫「缺，待補」，不自己補值
    confidence = fault_analysis.get("confidence")
    fault_text = f"{rule['name']}（信心 {confidence:.2f}）" if rule and confidence is not None else (rule["name"] if rule else MISSING)
    if fault_analysis.get("low_confidence"):
        fault_text += "，信心不足"
    description = "\n".join([
        f"報修症狀：{intake.get('symptom_summary') or MISSING}",
        f"設備：{intake.get('asset_id') or intake.get('asset_description') or MISSING}",
        f"故障分析：{fault_text}",
        f"手冊查證：{knowledge_answer.get('answer') if grounded else '沒有足夠依據，請主管確認'}",
    ])

    return {
        "suggested_title": title,
        "suggested_priority": priority,
        "suggested_actions": checklist,
        "safety_notes": list(SAFETY_NOTES),
        "description": description,
        "warning_codes": warning_codes,
        "warnings": [WARNING_MESSAGES[code] for code in warning_codes],
        "fields_to_complete": fields_to_complete,
        "method": "rule_baseline",
    }
