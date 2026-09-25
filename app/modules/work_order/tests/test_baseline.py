"""
M5 工單流程｜第 4 步測試：規則版（非 AI baseline，docs/05 第 7、10 節）

規則表根據上游結果決定工單建議：
- 故障類別 → 標題、優先級、檢查清單
- 故障分析信心不足 → 加警告，優先級不往下調（至少 medium）
- 報修人說有安全疑慮 → critical；影響程度 high → 至少 high
- 上游資料缺漏 → 標出缺的欄位，不自己補值
- 查手冊沒有足夠依據 → 加警告，不寫手冊內容

在本機執行（在 rtu-maintenance-platform 資料夾裡）：
    pytest app/modules/work_order -q
"""

import pytest

from app.modules.work_order.baseline import suggest

# 上游資料都齊全時的樣子（欄位照 docs/01 第 4.2 節、docs/03、docs/04）
INTAKE = {
    "site_code": "TPE-01",
    "asset_id": "RTU-03",
    "asset_description": None,
    "symptom_summary": "二樓辦公室很悶，出風口的風是熱的",
    "impact_level": "medium",
    "safety_concern": False,
}
FAULT = {"label": "oa_damper_stuck", "confidence": 0.87, "low_confidence": False}
KNOWLEDGE = {
    "answer": "依核准文件，可先檢查致動器連結、命令與回授是否一致。",
    "answer_status": "grounded",
    "refusal_reason": None,
}


def run(intake=None, fault=None, knowledge=None):
    """只改想測的那一份上游資料，其他用齊全的。"""
    return suggest({**INTAKE, **(intake or {})}, {**FAULT, **(fault or {})}, {**KNOWLEDGE, **(knowledge or {})})


@pytest.mark.parametrize("label,priority", [
    ("oa_damper_stuck", "high"),
    ("incorrect_economizer_setpoint", "medium"),
    ("supply_air_temperature_sensor_bias", "medium"),
    ("normal", "low"),
])
def test_each_fault_label_has_its_own_priority_and_checklist(label, priority):
    """四種故障分析結果，各有自己的標題、優先級和檢查清單；資料齊全時沒有警告。"""
    result = run(fault={"label": label})
    assert result["suggested_priority"] == priority
    assert result["suggested_title"]
    assert len(result["suggested_actions"]) >= 2
    assert result["warning_codes"] == []
    assert result["fields_to_complete"] == []


def test_different_faults_get_different_checklists():
    checklists = {tuple(run(fault={"label": label})["suggested_actions"])
                  for label in ("oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias", "normal")}
    assert len(checklists) == 4


def test_low_confidence_adds_warning_and_never_lowers_priority():
    """信心不足：加警告；「正常」也要至少 medium（可能其實有故障），本來 high 的不會被調低。"""
    normal = run(fault={"label": "normal", "low_confidence": True, "confidence": 0.41})
    assert normal["suggested_priority"] == "medium"
    assert "low_confidence" in normal["warning_codes"]

    stuck = run(fault={"low_confidence": True, "confidence": 0.52})
    assert stuck["suggested_priority"] == "high"
    assert "low_confidence" in stuck["warning_codes"]


def test_safety_concern_makes_it_critical():
    """報修人回報有安全疑慮，一律 critical，並提醒先確認現場安全。"""
    result = run(intake={"safety_concern": True}, fault={"label": "normal"})
    assert result["suggested_priority"] == "critical"
    assert "safety_concern" in result["warning_codes"]


def test_high_impact_is_at_least_high():
    result = run(intake={"impact_level": "high"}, fault={"label": "normal"})
    assert result["suggested_priority"] == "high"


def test_missing_upstream_data_is_flagged_not_invented():
    """上游缺資料：標出要人工補的欄位，不自己編一個設備編號（docs/05 第 10 節）。"""
    result = run(intake={"asset_id": None, "asset_description": None, "safety_concern": None})
    assert "missing_upstream_data" in result["warning_codes"]
    assert set(result["fields_to_complete"]) == {"asset_id", "safety_concern"}
    assert "RTU-" not in result["description"], "不可以自己補上沒有的設備編號"


def test_missing_fault_label_uses_general_checklist():
    """故障分析沒有結果：不猜故障，優先級 medium，用通用檢查清單，並要人工補上。"""
    result = run(fault={"label": None, "confidence": None})
    assert result["suggested_priority"] == "medium"
    assert "fault_label" in result["fields_to_complete"]
    assert "missing_upstream_data" in result["warning_codes"]


@pytest.mark.parametrize("status", ["insufficient_evidence", "conflicting_sources", "blocked_input"])
def test_knowledge_without_grounding_adds_warning_and_no_manual_text(status):
    """查手冊沒有足夠依據：加警告；說明裡不放手冊內容，檢查清單只用規則表的通用項目（docs/05 第 10 節）。"""
    result = run(knowledge={"answer_status": status, "answer": "（不應該出現的內容）", "refusal_reason": "找不到核准文件"})
    assert "knowledge_insufficient" in result["warning_codes"]
    assert "不應該出現的內容" not in result["description"]
    assert result["suggested_actions"] == run()["suggested_actions"]


def test_grounded_knowledge_answer_is_carried_into_description():
    """查手冊有依據：把回答帶進工單說明（固定表單直接帶入上游資料）。"""
    result = run()
    assert KNOWLEDGE["answer"] in result["description"]
    assert INTAKE["symptom_summary"] in result["description"]


def test_every_suggestion_has_safety_note_and_a_message_for_each_warning():
    result = run(intake={"safety_concern": True}, fault={"low_confidence": True},
                 knowledge={"answer_status": "insufficient_evidence"})
    assert result["safety_notes"], "每張工單都要有安全提醒"
    assert len(result["warnings"]) == len(result["warning_codes"]) == 3
