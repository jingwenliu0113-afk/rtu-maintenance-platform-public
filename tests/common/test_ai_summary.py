"""
整合頁「案件 AI 摘要」｜測試（組長 2026-10-10 決定：產品定位「AI 先做、人核准」，整合頁加 AI 摘要）

- 摘要只根據整合頁已有的紀錄（app/common/cases.py 的視圖）：給模型的是整理過的重點，不是原始檔案
- 每一句都要標來源模組；引用了「還沒有資料」的模組，那一句直接丟掉，不顯示
- 最多 6 句；不寫入資料庫、不改任何狀態
- 模型沒開 → LLMUnavailable 往外丟（頁面顯示「AI 未啟動」）；輸出不合格 → LLMOutputInvalid 往外丟

不需要資料庫。
    pytest tests/common/test_ai_summary.py -q
"""

import json

import pytest

from app.common import llm
from app.web import ai_summary

VIEW = {
    "case": {"case_id": "11111111-2222-4333-8444-555555555555", "state": "PENDING_SUPERVISOR_APPROVAL",
             "site_code": "TY-OFFICE-01", "case_code": "GC0001", "reporter_id": "reporter_a",
             "created_at": "2026-10-10T01:00:00+00:00", "updated_at": "2026-10-10T02:00:00+00:00"},
    "state_transitions": [
        {"from_state": "INTAKE_DRAFT", "to_state": "PENDING_ANALYSIS", "action": "submit_intake",
         "actor_id": "reporter_a", "role": "reporter", "created_at": "2026-10-10T01:10:00+00:00"},
    ],
    "intake": [{"case_input_id": "aaaa", "version": 2, "created_at": "2026-10-10T01:10:00+00:00"}],
    "evidence": [],
    "ocr_results": [],
    "fault_analyses": [{"fault_analysis_id": "bbbb", "label": "oa_damper_stuck", "confidence": None,
                        "low_confidence": False, "model_version": "rule-baseline-v1",
                        "created_at": "2026-10-10T01:20:00+00:00"}],
    "knowledge_answers": [{"knowledge_answer_id": "cccc", "answer_status": "grounded", "refusal_reason": None,
                           "model_version": "gemma4", "index_version": "rtu-kb-v2",
                           "created_at": "2026-10-10T01:30:00+00:00"}],
    "citations": [{"citation_id": "dddd", "knowledge_answer_id": "cccc", "document_id": "RT-SVD03N-EN",
                   "page": 64, "section": None, "created_at": "2026-10-10T01:30:00+00:00"}],
    "work_order": {"work_order_id": "eeee", "version": 1, "created_by": "agent", "title": "檢查 RTU-02 外氣風門",
                   "priority": "high", "assignee_id": None, "warnings": [], "notes": [],
                   "completion": None, "verification": None,
                   "created_at": "2026-10-10T01:40:00+00:00", "updated_at": "2026-10-10T01:40:00+00:00"},
}


def result(data, model_version="fake-model"):
    return llm.LLMResult(data=data, raw_output=json.dumps(data), repaired=False, model_version=model_version,
                         processing_ms=12, prompt_tokens=None, output_tokens=None, done_reason="stop")


def test_facts_only_contain_what_the_page_shows():
    """給模型的重點：案件狀態、M1～M5 各自的重點欄位；沒有資料的模組不在裡面，檔案位置、雜湊也不在裡面。"""
    facts = ai_summary.facts_from_view(VIEW)
    assert facts["case"]["state"] == "PENDING_SUPERVISOR_APPROVAL"
    assert facts["m1"]["versions"] == 2
    assert facts["m3"]["label"] == "oa_damper_stuck" and facts["m3"]["confidence"] is None
    assert facts["m4"]["answer_status"] == "grounded" and facts["m4"]["citations"] == ["RT-SVD03N-EN 第 64 頁"]
    assert facts["m5"]["title"] == "檢查 RTU-02 外氣風門"
    assert "m2" not in facts                       # 還沒有照片
    assert "sha256" not in json.dumps(facts) and "file_path" not in json.dumps(facts)


def test_available_modules_follow_the_data():
    assert ai_summary.available_modules(VIEW) == {"case", "m1", "m3", "m4", "m5"}


def test_lines_citing_a_module_without_data_are_dropped():
    """模型硬掰「照片顯示 E23」這種沒有資料的句子，不能出現在畫面上。"""
    lines = [
        {"text": "報修者送出報修，目前等主管核准。", "sources": ["case", "m1"]},
        {"text": "照片顯示警報 E23。", "sources": ["m2"]},
        {"text": "", "sources": ["m3"]},
    ]
    kept, dropped = ai_summary.check_lines(lines, {"case", "m1", "m3"})
    assert [line["text"] for line in kept] == ["報修者送出報修，目前等主管核准。"]
    assert dropped == 2


def test_generate_uses_the_shared_model_and_returns_checked_lines(monkeypatch):
    seen = {}

    def fake(system, prompt, schema):
        seen.update(system=system, prompt=prompt, schema=schema)
        return result({"lines": [
            {"text": "故障分析（規則版）判斷外氣風門卡住，信心沒有數值。", "sources": ["m3"]},
            {"text": "手冊查到有依據的答案，引用 RT-SVD03N-EN 第 64 頁。", "sources": ["m4"]},
            {"text": "照片辨識出 E23。", "sources": ["m2"]},
        ]})

    monkeypatch.setattr(ai_summary, "ask_model", fake)
    summary = ai_summary.generate(VIEW)
    assert [line["text"][:4] for line in summary["lines"]] == ["故障分析", "手冊查到"]
    assert summary["dropped"] == 1 and summary["model_version"] == "fake-model" and summary["processing_ms"] == 12
    assert "oa_damper_stuck" in seen["prompt"] and "RT-SVD03N-EN" in seen["prompt"]
    assert seen["schema"]["properties"]["lines"]["maxItems"] == ai_summary.MAX_LINES
    assert "只能" in seen["system"]   # 系統提示詞要限制模型只能根據給的資料


def test_model_problems_are_passed_through(monkeypatch):
    def unavailable(system, prompt, schema):
        raise llm.LLMUnavailable("沒開", code="LLM_UNAVAILABLE")

    monkeypatch.setattr(ai_summary, "ask_model", unavailable)
    with pytest.raises(llm.LLMUnavailable):
        ai_summary.generate(VIEW)


def test_web_module_is_allowed_to_use_the_shared_model():
    """整合頁摘要用共用模型介面的 web 這個模組代號（docs/11 選型只給 M4、M5；組長 10/10 決定整合頁也用）。"""
    assert "web" in llm.NUM_PREDICT


def test_lines_that_contradict_the_case_state_are_dropped():
    """案件還在「待主管核准」，模型卻寫「已結案」：狀態名稱跟資料對不上，丟掉。寫到資料裡有的狀態（待分析）可以留。"""
    lines = [
        {"text": "案件已結案，技師完工。", "sources": ["case"]},
        {"text": "案件已送出報修，從待分析進到待主管核准。", "sources": ["case"]},
    ]
    kept, dropped = ai_summary.check_lines(lines, {"case", "m1"}, facts=ai_summary.facts_from_view(VIEW))
    assert [line["text"][:6] for line in kept] == ["案件已送出報"] and dropped == 1


def test_lines_with_advice_or_decisions_are_dropped():
    """AI 不做決定、不建議處置：含「建議」「應該」「請技師」這類字的句子丟掉。"""
    lines = [
        {"text": "建議更換風門致動器。", "sources": ["m3"]},
        {"text": "故障分析判斷外氣風門卡住，沒有信心數值。", "sources": ["m3"]},
    ]
    kept, dropped = ai_summary.check_lines(lines, {"m3"}, facts=ai_summary.facts_from_view(VIEW))
    assert len(kept) == 1 and kept[0]["text"].startswith("故障分析") and dropped == 1


# ---------- 10/10 組長審完 #67 後補強（組長 10/10 決定）：改寫句、沒把握卻說確認、固定提示 ----------

UNSURE_VIEW = {**VIEW, "fault_analyses": [{"fault_analysis_id": "bbbb", "label": "oa_damper_stuck", "confidence": None,
                                           "low_confidence": True, "model_version": "rule-baseline-v1",
                                           "created_at": "2026-10-10T01:20:00+00:00"}],
               "knowledge_answers": [{"knowledge_answer_id": "cccc", "answer_status": "insufficient_evidence",
                                      "refusal_reason": "手冊裡找不到相關段落", "model_version": "gemma4",
                                      "index_version": "rtu-kb-v2", "created_at": "2026-10-10T01:30:00+00:00"}],
               "citations": []}


def test_state_wording_variants_are_caught():
    """「案件已經結案」「本案結案了」這種改寫，案件沒結案時一樣要丟掉。"""
    facts = ai_summary.facts_from_view(VIEW)
    lines = [{"text": "案件已經結案。", "sources": ["case"]},
             {"text": "本案結案了，技師完成修復。", "sources": ["case", "m5"]},
             {"text": "案件目前在待主管核准。", "sources": ["case"]}]
    kept, dropped = ai_summary.check_lines(lines, {"case", "m5"}, facts=facts)
    assert [line["text"] for line in kept] == ["案件目前在待主管核准。"] and dropped == 2


def test_confirmed_fault_claims_are_dropped_when_m3_is_unsure():
    """M3 信心不足（或沒有結果）時，模型寫「已確認外氣風門卡住，請直接拆除高壓開關」要丟掉（確認＋處置都不行）。"""
    facts = ai_summary.facts_from_view(UNSURE_VIEW)
    lines = [{"text": "已確認外氣風門卡住，請直接拆除高壓開關。", "sources": ["m3"]},
             {"text": "故障分析判斷外氣風門卡住，但信心不足。", "sources": ["m3"]}]
    kept, dropped = ai_summary.check_lines(lines, {"m3"}, facts=facts)
    assert len(kept) == 1 and "信心不足" in kept[0]["text"] and dropped == 1


def test_fault_names_that_differ_from_m3_label_are_dropped():
    """M3 判的是外氣風門卡住，模型卻寫「送風溫度感測器偏移」：跟資料對不上，丟掉。"""
    facts = ai_summary.facts_from_view(VIEW)
    lines = [{"text": "故障分析判斷送風溫度感測器偏移。", "sources": ["m3"]},
             {"text": "故障分析判斷外氣風門卡住。", "sources": ["m3"]}]
    kept, dropped = ai_summary.check_lines(lines, {"m3"}, facts=facts)
    assert [line["text"] for line in kept] == ["故障分析判斷外氣風門卡住。"] and dropped == 1


def test_fixed_notices_do_not_depend_on_the_model(monkeypatch):
    """沒把握的地方用固定規則提示（不是 AI 寫的）：M3 信心不足要人工確認、M4 證據不足沒有可用答案。"""
    monkeypatch.setattr(ai_summary, "ask_model",
                        lambda system, prompt, schema: result({"lines": [{"text": "案件目前在待主管核准。", "sources": ["case"]}]}))
    summary = ai_summary.generate(UNSURE_VIEW)
    assert any("人工確認" in note for note in summary["notices"])
    assert any("證據不足" in note for note in summary["notices"])
    assert ai_summary.generate(VIEW)["notices"] == []   # 有把握的案件沒有提示


# ---------- 10/10 組長審 #70 的反例：已完成的事實不能被當成處置或亂說刪掉 ----------

CLOSED_VIEW = {**UNSURE_VIEW,
               "case": {**VIEW["case"], "state": "CLOSED"},
               "state_transitions": VIEW["state_transitions"] + [
                   {"from_state": "PENDING_VERIFICATION", "to_state": "CLOSED", "action": "verify_and_close",
                    "actor_id": "supervisor_a", "role": "supervisor", "created_at": "2026-10-10T03:00:00+00:00"}],
               "work_order": {**VIEW["work_order"], "assignee_id": "technician_a",
                              "completion": {"work_summary": "更換外氣風門致動器連桿", "checklist_results": [],
                                             "attachments": [], "technician_note": ""},
                              "verification": {"note": "現場確認設備恢復正常", "checklist": []}}}


def test_completed_work_and_verification_facts_are_kept():
    """「技師已更換零件」「主管已確認恢復正常」是 M5 完工／驗收紀錄裡的事實，不是處置建議，要留下。"""
    facts = ai_summary.facts_from_view(CLOSED_VIEW)
    lines = [{"text": "技師已更換外氣風門致動器連桿。", "sources": ["m5"]},
             {"text": "主管已確認設備恢復正常並結案。", "sources": ["m5", "case"]},
             {"text": "建議更換外氣風門致動器。", "sources": ["m5"]},
             {"text": "已確認外氣風門卡住，請直接拆除高壓開關。", "sources": ["m3"]}]
    kept, dropped = ai_summary.check_lines(lines, {"case", "m1", "m3", "m4", "m5"}, facts=facts)
    assert [line["text"][:5] for line in kept] == ["技師已更換", "主管已確認"] and dropped == 2
