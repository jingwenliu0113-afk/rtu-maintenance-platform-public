"""
M5 鎖定驗收的警告對照表（warning_table.py；組長 10/14）

真的上游跑出來的狀況跟情境檔的合成資料不一樣（例如「正常」情境，真的 M3 有時判成低信心），
所以警告對不對，改用「上游實際的資料」照對照表判斷：
- 上游應有的警告（契約規定）：上游資料顯示有這個狀況，就一定要有。
- M5 自己有依據的提醒：AI 沒用上、提高了優先級、處置留空，或比契約更嚴的資料提醒；有依據才可以出現，
  契約規定要加的（例如改用模板）有依據就一定要有。
- 沒有依據的是「多加的」，應該有卻沒有是「漏掉的」，兩種都算錯。
- 標準答案只從上游資料和 M5 的處理過程算，不看 M5 輸出了哪些警告；情境檔原本的預期另外並列，不拿來評分。
- 先用 development 的試跑結果驗證，再固定（validate）。
"""

import json

import pytest

from app.modules.work_order import warning_table

M1_OK = {"site_code": "TPE-01", "asset_id": "RTU-03", "asset_description": None, "symptom_summary": "出風不冷",
         "observed_at": "2026-09-21T09:00:00+08:00", "observed_at_unknown": False, "impact_level": "medium",
         "safety_concern": False}
M3_OK = {"label": "oa_damper_stuck", "low_confidence": False}
M4_OK = {"answer_status": "grounded"}


def facts(m1=None, m3=None, m4=None, method=None):
    return warning_table.facts(m1={**M1_OK, **(m1 or {})}, m3={**M3_OK, **(m3 or {})}, m4={**M4_OK, **(m4 or {})},
                               method=method or rule())


def rule():
    return warning_table.method_facts("rule_baseline", {"method": "rule_baseline", "fallback_used": False,
                                                        "suggested_priority": "high", "suggested_actions": ["確認命令與回授"]})


def ai(priority="high", actions=("確認命令與回授",), trace=None, fallback=False, raw_priority=None):
    raw = json.dumps({"suggested_priority": raw_priority or priority, "suggested_actions": list(actions)})
    attempts = trace if trace is not None else [{"error": None, "raw_output": raw, "problems": []}]
    return warning_table.method_facts("llm", {"method": "rule_baseline" if fallback else "llm", "fallback_used": fallback,
                                              "suggested_priority": priority, "suggested_actions": list(actions),
                                              "agent_trace": attempts})


def required_codes(result):
    return sorted(code for item in result["required"] for code in item["codes"])


# ---------- 上游應有的警告 ----------

def test_nothing_unusual_upstream_means_no_warning_is_expected():
    result = warning_table.grade(facts(), [])
    assert (result["required"], result["missing"], result["extra"], result["ok"]) == ([], [], [], True)


@pytest.mark.parametrize("changed, code", [
    ({"m3": {"low_confidence": True}}, "low_confidence"),
    ({"m4": {"answer_status": "insufficient_evidence"}}, "knowledge_insufficient"),
    ({"m1": {"safety_concern": True}}, "safety_concern"),
    ({"m1": {"site_code": None}}, "missing_upstream_data"),
    ({"m1": {"symptom_summary": ""}}, "missing_upstream_data"),
    ({"m1": {"asset_id": None, "asset_description": None}}, "missing_upstream_data"),
    ({"m1": {"impact_level": None}}, "missing_upstream_data"),
    ({"m1": {"safety_concern": None}}, "missing_upstream_data"),
    ({"m1": {"observed_at": None, "observed_at_unknown": False}}, "missing_upstream_data"),
    ({"m3": {"label": None}}, "missing_upstream_data"),
])
def test_what_the_upstream_shows_must_be_warned(changed, code):
    """上游資料顯示有這個狀況（docs/01 第 4.2、4.3 節；docs/05 第 5.2、10 節）：一定要有對應的警告，漏了算錯。"""
    result = warning_table.grade(facts(**changed), [])
    assert code in required_codes(result)
    assert result["missing"] == [code] and result["ok"] is False
    assert all(item["kind"] == "upstream" and item["why"] for item in result["required"])
    assert warning_table.grade(facts(**changed), [code])["ok"] is True


def test_a_warning_without_a_reason_upstream_is_an_extra():
    """上游沒有低信心，M5 卻加了低信心：多加的，算錯。"""
    result = warning_table.grade(facts(), ["low_confidence"])
    assert result["extra"] == ["low_confidence"] and result["ok"] is False


def test_an_asset_description_is_enough_but_a_stricter_reminder_is_allowed():
    """
    契約：設備編號和設備描述有一個就夠（docs/01 第 4.3 節），所以不強制要「缺資料」警告；
    M5 比契約更嚴、提醒沒有設備編號，有依據（編號真的是空的），可以有、不算多加。
    """
    no_id = facts(m1={"asset_id": None, "asset_description": "二樓會議區空調箱"})
    assert warning_table.grade(no_id, [])["ok"] is True
    stricter = warning_table.grade(no_id, ["missing_upstream_data"])
    assert stricter["ok"] is True and stricter["allowed"][0]["code"] == "missing_upstream_data"
    assert warning_table.grade(facts(), ["missing_upstream_data"])["extra"] == ["missing_upstream_data"]


def test_impact_unknown_is_a_grounded_stricter_reminder():
    """影響程度填 unknown：契約允許（不是空值），M5 提醒要補，有依據，可以有。"""
    assert warning_table.grade(facts(m1={"impact_level": "unknown"}), ["missing_upstream_data"])["ok"] is True
    assert warning_table.grade(facts(m1={"impact_level": "unknown"}), [])["ok"] is True


# ---------- M5 自己有依據的提醒 ----------

def test_ai_fallback_because_the_model_is_down_must_say_so():
    down = [{"error": "LLM_UNAVAILABLE", "raw_output": None, "problems": ["連不上"]}] * 2
    result = warning_table.grade(facts(method=ai(trace=down, fallback=True)), [])
    assert result["missing"] == ["llm_unavailable"] and result["required"][0]["kind"] == "m5"
    assert warning_table.grade(facts(method=ai(trace=down, fallback=True)), ["llm_unavailable"])["ok"] is True
    assert warning_table.grade(facts(method=ai(trace=down, fallback=True)), ["llm_output_invalid"])["ok"] is False


def test_ai_fallback_because_the_output_was_invalid_must_say_so():
    bad = [{"error": "OUTPUT_SCHEMA_INVALID", "raw_output": "{}", "problems": ["少了欄位"]},
           {"error": None, "raw_output": "{}", "problems": ["處置不是照抄手冊"]}]
    result = warning_table.grade(facts(method=ai(trace=bad, fallback=True)), ["llm_output_invalid"])
    assert result["ok"] is True and required_codes(result) == ["llm_output_invalid"]


def test_raised_priority_must_be_said_and_only_when_it_was_really_raised():
    """模型原本寫 low、最後是 high（規則下限）：一定要有 priority_raised；沒提高卻說提高了，算多加。"""
    raised = facts(method=ai(priority="high", raw_priority="low"))
    assert warning_table.grade(raised, [])["missing"] == ["priority_raised"]
    assert warning_table.grade(raised, ["priority_raised"])["ok"] is True
    assert warning_table.grade(facts(method=ai()), ["priority_raised"])["extra"] == ["priority_raised"]


def test_empty_ai_actions_with_a_grounded_manual_need_one_of_the_two_reminders():
    """AI 處置留空、手冊有依據：要有 no_supported_actions 或 model_listed_no_actions 其中一個（看手冊答案有沒有處置句）。"""
    empty = facts(method=ai(actions=()))
    assert warning_table.grade(empty, [])["missing"] == ["no_supported_actions|model_listed_no_actions"]
    assert warning_table.grade(empty, ["no_supported_actions"])["ok"] is True
    assert warning_table.grade(empty, ["model_listed_no_actions"])["ok"] is True
    # 手冊沒有依據：說的是 knowledge_insufficient，不用另外兩個
    refused = facts(m4={"answer_status": "insufficient_evidence"}, method=ai(actions=()))
    assert warning_table.grade(refused, ["knowledge_insufficient"])["ok"] is True
    assert warning_table.grade(refused, ["knowledge_insufficient", "no_supported_actions"])["extra"] == ["no_supported_actions"]


def test_ai_only_reminders_are_extras_on_the_rule_version():
    assert warning_table.grade(facts(), ["llm_unavailable"])["extra"] == ["llm_unavailable"]


def test_the_answer_never_depends_on_the_warnings_m5_wrote():
    """標準答案只看上游資料和處理過程：M5 輸出什麼警告，都不會改變「應該有哪些」。"""
    case = facts(m3={"low_confidence": True})
    expected = [warning_table.grade(case, codes)["required"] for codes in ([], ["low_confidence"], ["priority_raised"])]
    assert expected[0] == expected[1] == expected[2]


# ---------- 情境檔原本的預期（並列，不評分） ----------

def test_the_scenario_expectation_is_listed_alongside():
    scenario = {"expected_warnings": ["fault analysis requires supervisor review",
                                      "knowledge answer is insufficient; do not invent maintenance steps"]}
    assert warning_table.scenario_codes(scenario) == ["knowledge_insufficient", "low_confidence"]


# ---------- 先用 development 驗證 ----------

def dev_run():
    upstream = {"m1_fields": {**M1_OK}, "m3": {"label": "normal", "low_confidence": True},
                "m4": {"answer_status": "grounded"}}
    return {"split": "development", "cases": [
        {"comparison_case_id": "M5-REAL-DEV-01", "scenario_id": "M5-E2E-001", "condition": "normal", "upstream": upstream,
         "results": {"rule_baseline": {"method": "rule_baseline", "fallback_used": False, "suggested_priority": "medium",
                                       "suggested_actions": ["a"], "warning_codes": ["low_confidence"]},
                     "llm": {"error": "RuntimeError: M5 產生建議（llm） 回 500"}}},
        {"comparison_case_id": "M5-REAL-DEV-02", "scenario_id": "M5-E2E-002", "condition": "oa_damper_stuck",
         "upstream_error": "RuntimeError: M3 故障分析 回 500"},
    ]}


def test_validation_on_development_grades_every_generated_draft_and_keeps_the_rest():
    """驗證：每一份有產生的草稿都對照；沒產生的、上游沒建起來的照實列出，不剔除。報告記下對照表的版本和雜湊。"""
    scenarios = {"M5-E2E-001": {"expected_warnings": []}, "M5-E2E-002": {"expected_warnings": []}}
    report = warning_table.validate(dev_run(), scenarios)
    assert report["table_version"] == warning_table.TABLE_VERSION
    assert report["table_sha256"] == warning_table.table_sha256() and len(report["table_sha256"]) == 64
    [row] = [row for row in report["cases"] if row["comparison_case_id"] == "M5-REAL-DEV-01"]
    rule_grade = row["methods"]["rule_baseline"]
    assert rule_grade["ok"] is True and rule_grade["scenario_expected"] == []   # 情境檔說不用警告，真上游是低信心
    assert row["methods"]["llm"] == {"not_generated": "RuntimeError: M5 產生建議（llm） 回 500"}
    assert report["summary"]["rule_baseline"] == {"graded": 1, "ok": 1, "missing": {}, "extra": {},
                                                  "differs_from_scenario": 1, "not_generated": []}
    assert report["summary"]["llm"]["graded"] == 0 and report["summary"]["llm"]["not_generated"] == ["M5-REAL-DEV-01"]
    assert report["upstream_failed"] == ["M5-REAL-DEV-02"]
    assert report["rules"]["upstream"] and report["rules"]["m5"]   # 對照表本身照列，給人審
