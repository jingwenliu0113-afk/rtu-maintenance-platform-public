"""
M5 工單流程｜第 4 步測試：規則版（非 AI baseline，docs/05 第 7、10 節）

規則表根據上游結果決定工單建議：
- 故障類別 → 標題、優先級、檢查清單
- 故障分析信心不足 → 加警告，優先級不往下調（至少 medium）
- 報修人說有安全疑慮 → critical；影響程度 high → 至少 high
- 上游資料缺漏 → 標出缺的欄位，不自己補值
- 查手冊沒有足夠依據 → 加警告，不寫手冊內容
- M2 照片：只用人工確認過的值（有效值）寫進說明；沒確認或要重拍的不採用、加警告（機器讀的值不能冒充確認）

在本機執行（在 rtu-maintenance-platform 資料夾裡）：
    pytest app/modules/work_order -q
"""

import pytest

from app.modules.work_order.baseline import suggest
from app.modules.work_order.tests.conftest import photo_data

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


# ---------- M2 照片（#85 之後讀得到真的照片；組長 10/10：M5 用有效值，不能冒充確認） ----------

def with_photos(*photos):
    return suggest(INTAKE, FAULT, KNOWLEDGE, photos=list(photos))


def test_reviewed_photo_values_go_into_the_description():
    """人工確認過的照片：把有效值（警報碼、讀數）帶進工單說明，不加照片警告。"""
    result = with_photos(photo_data("confirmed"))
    assert "照片辨識：警報 E23、SAT 13.9 C、OAD 100 %、RAT 20.2 C（人工確認過）" in result["description"]
    assert not {"evidence_unreviewed", "evidence_recapture"} & set(result["warning_codes"])


def test_corrected_photo_uses_the_human_value_not_the_model_value():
    """人工修正過：用修正後的值，機器讀錯的 E07、18.8 不出現。"""
    result = with_photos(photo_data("corrected", effective={"alarm_code": "E08", "readings": []}))
    assert "警報 E08" in result["description"]
    assert "E07" not in result["description"] and "18.8" not in result["description"]


@pytest.mark.parametrize("review", ["unreviewed", "rejected"])
def test_photo_without_human_confirmation_is_not_used(review):
    """沒有人工確認（還沒覆核、被駁回）：不採用照片上的值、加警告；機器讀的值不寫進說明，免得被當成已確認。"""
    result = with_photos(photo_data(review))
    assert "evidence_unreviewed" in result["warning_codes"]
    assert "E07" not in result["description"] and "18.8" not in result["description"]
    assert "1 張沒有人工確認，沒有採用" in result["description"]


def test_photo_needing_recapture_is_not_used():
    """照片品質不足要重拍：不採用、加「要重拍」的警告（不再另外算成沒覆核）。"""
    result = with_photos(photo_data("unreviewed", quality="needs_recapture"))
    assert "evidence_recapture" in result["warning_codes"]
    assert "evidence_unreviewed" not in result["warning_codes"]
    assert "1 張要重拍，沒有採用" in result["description"]


def test_photo_a_person_asked_to_recapture_says_recapture():
    """機器判讀得出來，但覆核的人要求重拍（review_status 是 rejected）：交接寫「要重拍」，不是「沒有人工確認」。"""
    result = with_photos(photo_data("rejected", decision="request_recapture"))
    assert "evidence_recapture" in result["warning_codes"]
    assert "evidence_unreviewed" not in result["warning_codes"]
    assert "1 張要重拍，沒有採用" in result["description"]


def test_photos_do_not_change_the_priority_or_actions():
    """照片只補說明和警告；優先級、檢查清單照舊由故障分析和報修決定。"""
    for photo in (photo_data("confirmed"), photo_data("unreviewed"), photo_data("unreviewed", quality="needs_recapture")):
        result = with_photos(photo)
        assert (result["suggested_priority"], result["suggested_actions"]) == (run()["suggested_priority"],
                                                                               run()["suggested_actions"])


def test_no_photos_keeps_the_suggestion_unchanged():
    """沒有照片：跟原本一模一樣，說明裡沒有照片那一行（比較用的情境、鎖定驗收都不受影響）。"""
    assert with_photos() == run()
    assert "照片" not in run()["description"]



# ---------- M3 降級判斷（整段沒有冷卻資料，#135）：工單說明要寫出來，主管不用回 M3 頁面才知道 ----------

DEGRADED = {"label": "oa_damper_stuck", "confidence": None, "low_confidence": True,
            "method": "rule_based_degraded", "baseline": {"rule": "R1", "rules_not_checked": ["R2"]}}


def _fault_line(result):
    return next(line for line in result["description"].splitlines() if line.startswith("故障分析："))


def test_degraded_fault_analysis_is_explained_in_the_description():
    """降級判斷：故障分析那一行寫明沒有冷卻資料、送風溫度感測器偏移沒有檢查、沒有 AI 對照。"""
    line = _fault_line(run(fault=DEGRADED))
    assert "信心不足" in line
    assert "降級判斷" in line
    assert "沒有冷卻資料" in line
    assert "送風溫度感測器偏移沒有檢查" in line


def test_degraded_unknown_is_also_explained():
    """降級判斷都沒中（unknown）：照樣寫原因，主管才知道為什麼沒有故障類別。"""
    line = _fault_line(run(fault={**DEGRADED, "label": "unknown"}))
    assert "降級判斷" in line


def test_degraded_note_does_not_change_priority_warnings_or_actions():
    """只多一句說明：優先級、警告、檢查清單跟一般的低信心一樣（不新增警告代碼，鎖定的警告對照表不受影響）。"""
    plain = run(fault={**DEGRADED, "method": "rule_based"})
    degraded = run(fault=DEGRADED)
    for key in ("suggested_priority", "warning_codes", "suggested_actions", "suggested_title", "fields_to_complete"):
        assert degraded[key] == plain[key]
    assert "降級" not in plain["description"]


def test_non_degraded_results_are_unchanged():
    """不是降級判斷時，說明裡不會出現這句（原本的案件、鎖定驗收都不受影響）。"""
    for method in (None, "rule_based", "fallback_rule_based", "none"):
        assert "降級" not in run(fault={"method": method, "low_confidence": True})["description"]


def test_real_m3_degraded_record_is_recognised():
    """用真的 M3（service.analyze，不寫資料庫）：Golden 片段拿掉冷卻資料，M5 認得出是降級判斷。"""
    import json
    from pathlib import Path

    from app.modules.fault_analysis import service

    samples = Path(__file__).resolve().parents[2] / "fault_analysis" / "samples" / "demo_windows.json"
    golden = next(s for s in json.loads(samples.read_text(encoding="utf-8")) if s["group"] == "golden")
    observations = [{k: v for k, v in row.items() if k != "cooling_call"} for row in golden["observations"]]
    record = service.analyze("case", "t", "t", observations, [])
    assert record["method"] == service.DEGRADED_METHOD
    assert "降級判斷" in _fault_line(suggest(INTAKE, record, KNOWLEDGE))
