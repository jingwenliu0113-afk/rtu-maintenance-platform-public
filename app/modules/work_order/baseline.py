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
    "evidence_unreviewed": "照片辨識結果還沒有人工確認：工單沒有採用照片上的警報碼和讀數，請先完成覆核",
    "evidence_recapture": "照片品質不足、要重拍：工單沒有採用照片內容，請報修人重拍",
}

MISSING = "（缺，待補）"

# M3 整段沒有冷卻資料時的降級判斷（M3 #135，method 跟 fault_analysis/service.py 的 DEGRADED_METHOD 一樣，測試有比對）。
# 只在工單說明多寫一句原因：優先級、警告代碼、檢查清單都照一般的低信心處理，鎖定的警告對照表不受影響。
DEGRADED_FAULT_METHOD = "rule_based_degraded"
DEGRADED_FAULT_NOTE = "（降級判斷：整段沒有冷卻資料，送風溫度感測器偏移沒有檢查，也沒有 AI 對照）"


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


def _number(value: Any) -> str:
    """讀數照原值寫：13.9 → "13.9"、100.0 → "100"；不是數字就原樣轉成文字（不因為格式怪就讓建議失敗）。"""
    return f"{value:g}" if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)


def _photo_summary(photos: list[dict[str, Any]]) -> tuple[str | None, list[str]]:
    """
    M2 照片（view evidence_current 的 data）寫進說明的那一行，和要加的警告（組長 10/10：M5 用有效值，不能冒充確認）。
    只有人工確認或修正過的照片才採用，而且用人工的有效值（effective_result）；機器讀的值（model_result）一律不寫，
    免得被當成已確認。要重拍的、還沒確認（或被駁回）的只算張數、加警告。
    要不要重拍看有效品質狀態（effective_quality_status，migration 009）：機器判讀要重拍、或覆核的人要求重拍都算。
    """
    if not photos:
        return None, []
    parts: list[str] = []
    recapture = [photo for photo in photos
                 if photo.get("effective_quality_status", photo.get("quality_status")) == "needs_recapture"]
    usable = [photo for photo in photos if photo not in recapture]
    reviewed = [photo for photo in usable if not photo.get("needs_human_review") and photo.get("effective_result")]
    unreviewed = [photo for photo in usable if photo not in reviewed]
    for photo in reviewed:
        result = photo["effective_result"]
        values = [f"警報 {result['alarm_code']}" if result.get("alarm_code") else "沒有警報碼"]
        values += [f"{item.get('name')} {_number(item.get('value'))} {item.get('unit') or ''}".strip()
                   for item in result.get("readings") or []]
        parts.append(f"{'、'.join(values)}（人工確認過）")
    if unreviewed:
        parts.append(f"{len(unreviewed)} 張沒有人工確認，沒有採用")
    if recapture:
        parts.append(f"{len(recapture)} 張要重拍，沒有採用")
    codes = (["evidence_unreviewed"] if unreviewed else []) + (["evidence_recapture"] if recapture else [])
    return f"照片辨識：{'；'.join(parts)}", codes


def suggest(intake: dict[str, Any] | None, fault_analysis: dict[str, Any] | None,
            knowledge_answer: dict[str, Any] | None, photos: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """
    依規則表產生工單建議。上游缺的東西只標出來，不猜。
    photos：M2 照片（view evidence_current 的 data）；只補說明和警告，不改優先級和檢查清單。沒有照片時跟原本一模一樣。
    """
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
    photo_line, photo_codes = _photo_summary(photos or [])
    warning_codes += photo_codes

    # 固定表單：上游欄位直接帶入，缺的就寫「缺，待補」，不自己補值
    confidence = fault_analysis.get("confidence")
    fault_text = f"{rule['name']}（信心 {confidence:.2f}）" if rule and confidence is not None else (rule["name"] if rule else MISSING)
    if fault_analysis.get("low_confidence"):
        fault_text += "，信心不足"
    if fault_analysis.get("method") == DEGRADED_FAULT_METHOD:
        fault_text += DEGRADED_FAULT_NOTE
    description = "\n".join([
        f"報修症狀：{intake.get('symptom_summary') or MISSING}",
        f"設備：{intake.get('asset_id') or intake.get('asset_description') or MISSING}",
        f"故障分析：{fault_text}",
        f"手冊查證：{knowledge_answer.get('answer') if grounded else '沒有足夠依據，請主管確認'}",
        *([photo_line] if photo_line else []),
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
