"""
M5 AI 版的低信心措辭防護（docs/05 第 10 節第 2 點；組長 10/18 重審）

v2 開發組審核（AI 協助、由組長確認）看到：上游低信心時，AI 把推測寫成標題裡的確定原因（「供應空氣溫度感測器偏差導致……」），
也把「報修沒回報安全疑慮」寫成「無特定安全風險」。這裡用合成資料（假的模型，輸出照開發組實際看到的寫法）確認：
- 上游低信心、缺資料、手冊證據不足時，標題描述報修症狀並標明「原因待確認」，不寫故障原因
- 沒有現場風險確認的依據，安全提醒不能寫「沒有安全風險」；規則版的 SOP 提醒照樣保留
- 模型原始輸出照存（agent_trace），記下防護版本和改了哪些欄位

    pytest app/modules/work_order/tests/test_wording_guard.py -q
"""

import pytest

from app.modules.work_order import agent, baseline
from app.modules.work_order.tests.conftest import agree
from app.modules.work_order.tests.test_agent import records

SENSOR = "supply_air_temperature_sensor_bias"
CAUSE_PENDING = "原因待確認"
NO_RISK_REPLACEMENT = "報修資料未回報特定安全疑慮；現場風險仍待確認，請依現場核准 SOP 處理。"


def model_says(title=None, safety_notes=None):
    """假的模型：在合格建議（agree）上換掉標題、安全提醒。"""
    def reply(agent_input):
        output = agree(agent_input)
        if title is not None:
            output["suggested_title"] = title
        if safety_notes is not None:
            output["safety_notes"] = list(safety_notes)
        return output
    return reply


UNCERTAIN = {
    "低信心": dict(label=SENSOR, low_confidence=True),
    "手冊證據不足": dict(label=SENSOR, answer_status="insufficient_evidence"),
    "M3 判斷不出來": dict(label="unknown", low_confidence=True),
}


# ---------- 標題 ----------

@pytest.mark.parametrize("title", ["供應空氣溫度感測器偏差導致溫度控制異常",           # 開發組 DEV-14、16
                                   "供應空氣溫度感測器偏差異常",                      # DEV-11：把推測當成問題本身
                                   "畫面溫度與現場差異 (supply_air_temperature_sensor_bias)"])
@pytest.mark.parametrize("situation", UNCERTAIN)
def test_uncertain_upstream_title_describes_symptom_not_the_guessed_cause(fake_model, situation, title):
    fake_model(model_says(title=title))
    suggestion = agent.suggest(*records(**UNCERTAIN[situation]))
    assert suggestion["suggested_title"] == f"RTU-03 二樓出風口的風是熱的，{CAUSE_PENDING}", "設備＋報修症狀＋原因待確認"
    assert "suggested_title" in suggestion["wording_guard"]["changed_fields"]
    assert title in suggestion["agent_trace"][-1]["raw_output"], "模型原始輸出照存"


def test_uncertain_symptom_title_keeps_its_wording_and_marks_cause_pending(fake_model):
    """標題本來就是描述症狀（沒寫原因）：保留模型的寫法，只標明原因待確認。"""
    fake_model(model_says(title="畫面溫度與現場溫度差異過大"))
    suggestion = agent.suggest(*records(label=SENSOR, low_confidence=True))
    assert suggestion["suggested_title"] == f"畫面溫度與現場溫度差異過大，{CAUSE_PENDING}"


def test_title_already_marked_cause_pending_is_left_alone(fake_model):
    fake_model(model_says(title=f"RTU-10 早晚過冷、中午降溫異常，{CAUSE_PENDING}"))
    suggestion = agent.suggest(*records(label=SENSOR, low_confidence=True))
    assert suggestion["suggested_title"] == f"RTU-10 早晚過冷、中午降溫異常，{CAUSE_PENDING}"
    assert "suggested_title" not in suggestion["wording_guard"]["changed_fields"]


def test_missing_asset_uses_the_symptom_only(fake_model):
    """缺設備（缺資料）：只寫報修症狀，不自己補設備。"""
    fake_model(model_says(title="供應空氣溫度感測器偏差導致溫度控制異常"))
    suggestion = agent.suggest(*records(label=SENSOR, low_confidence=True, asset_id=None))
    assert "missing_upstream_data" in suggestion["warning_codes"]
    assert suggestion["suggested_title"] == f"二樓出風口的風是熱的，{CAUSE_PENDING}"


def test_confident_and_grounded_upstream_keeps_the_model_title(fake_model):
    """上游有把握、手冊有依據：標題照模型寫的，不加「原因待確認」。"""
    fake_model(model_says(title="供應空氣溫度感測器偏差異常"))
    suggestion = agent.suggest(*records(label=SENSOR))
    assert suggestion["warning_codes"] == []
    assert suggestion["suggested_title"] == "供應空氣溫度感測器偏差異常"
    assert suggestion["wording_guard"]["changed_fields"] == []


# ---------- 安全提醒 ----------

@pytest.mark.parametrize("claim", ["無特定安全風險，請依現場核准 SOP 處理。",          # 開發組 DEV-06、11、14、16
                                   "無明顯安全風險，請依現場核准 SOP 處理。",          # DEV-07
                                   "無特定安全風險，請依現場標準作業程序處理。",        # DEV-12
                                   "沒有安全風險"])
@pytest.mark.parametrize("upstream", [dict(label=SENSOR), dict(label=SENSOR, low_confidence=True)])
def test_safety_notes_never_claim_there_is_no_risk(fake_model, claim, upstream):
    """建議當下沒有現場查核資料（報修人說沒有安全疑慮不是現場確認）：不管上游有沒有把握，都不能寫沒有風險。"""
    fake_model(model_says(safety_notes=["確認風門連桿前先上鎖掛牌", claim]))
    suggestion = agent.suggest(*records(**upstream))
    notes = suggestion["safety_notes"]
    assert claim not in notes
    assert NO_RISK_REPLACEMENT in notes
    assert notes[:len(baseline.SAFETY_NOTES)] == baseline.SAFETY_NOTES, "規則版的 SOP 提醒照樣保留、在最前面"
    assert "確認風門連桿前先上鎖掛牌" in notes, "其他安全提醒不動"
    assert "safety_notes" in suggestion["wording_guard"]["changed_fields"]
    assert claim in suggestion["agent_trace"][-1]["raw_output"], "模型原始輸出照存"


def test_safety_notes_without_a_no_risk_claim_are_unchanged(fake_model):
    fake_model(model_says(safety_notes=["報修人未回報安全疑慮，仍請依現場核准 SOP 處理"]))
    suggestion = agent.suggest(*records(label=SENSOR, low_confidence=True))
    assert suggestion["safety_notes"] == baseline.SAFETY_NOTES + ["報修人未回報安全疑慮，仍請依現場核准 SOP 處理"]
    assert "safety_notes" not in suggestion["wording_guard"]["changed_fields"]


# ---------- 版本與範圍 ----------

def test_guard_version_is_recorded_and_prompt_is_unchanged(fake_model):
    fake_model(agree)
    suggestion = agent.suggest(*records())
    assert suggestion["wording_guard"]["version"] == agent.WORDING_GUARD_VERSION == "m5-wording-guard-v1"
    assert suggestion["prompt_version"] == "m5-agent-prompt-v2", "提示詞沒改，防護是模型輸出之後的固定規則"


def test_fixed_template_fallback_is_not_touched(fake_model):
    """模型不能用、改用規則版固定模板：內容照規則版（規則版本來就不寫原因、不寫沒有風險）。"""
    rule = baseline.suggest(*(record["data"] for record in records(label=SENSOR, low_confidence=True)))
    suggestion = agent.suggest(*records(label=SENSOR, low_confidence=True))   # 預設假模型＝不能用
    assert suggestion["fallback_used"] is True
    assert suggestion["suggested_title"] == rule["suggested_title"]
    assert suggestion["safety_notes"] == rule["safety_notes"]


# ---------- development 驗證：v2 開發組 19 份 AI 草稿的模型原始輸出，重新套上防護 ----------
# 不叫模型、不碰鎖定組；只讀已提交的 v2 開發試跑結果檔（模型原始輸出在 agent_trace）。
# 審核（AI 協助、由組長確認；#118 的 20261013T155252Z_real_development_reviews.json）改的 9 欄：
REVIEWED_TITLES = {"M5-REAL-DEV-12", "M5-REAL-DEV-14", "M5-REAL-DEV-16"}
REVIEWED_SAFETY = {"M5-REAL-DEV-06", "M5-REAL-DEV-07", "M5-REAL-DEV-11", "M5-REAL-DEV-12", "M5-REAL-DEV-14",
                   "M5-REAL-DEV-16"}


def v2_development_outputs():
    """每一案：(案件, M1 報修欄位, AI 版的警告, 模型最後一次的原始輸出)。"""
    import json

    from app.modules.work_order import real_compare
    run = json.loads((real_compare.OUTPUT_DIR / "20261013T155252Z_real_development.json").read_text(encoding="utf-8"))
    for row in run["cases"]:
        result = row["results"]["llm"]
        if result.get("fallback_used") or not result.get("agent_trace"):
            continue
        yield (row["comparison_case_id"], row["upstream"]["m1_fields"], result["warning_codes"],
               json.loads(result["agent_trace"][-1]["raw_output"]))


def test_guard_on_v2_development_catches_every_reviewed_wording_problem():
    cases = list(v2_development_outputs())
    assert len(cases) == 19
    titles_changed, safety_changed = set(), set()
    for case, intake, codes, output in cases:
        title = agent.guard_title(output["suggested_title"], intake, codes)
        notes = agent.guard_safety_notes(output["safety_notes"])
        if title != output["suggested_title"]:
            titles_changed.add(case)
        if notes != list(dict.fromkeys(output["safety_notes"])):
            safety_changed.add(case)
        if agent.UNCERTAIN_CODES & set(codes):
            assert agent.CAUSE_PENDING in title and not agent._CAUSE_WORDS.search(title), (case, title)
        assert not any(agent._NO_RISK.search(note) for note in notes), (case, notes)
    assert REVIEWED_TITLES <= titles_changed, "審核改掉的 3 個標題都要被防護抓到"
    assert safety_changed == REVIEWED_SAFETY, "審核改掉的 6 句「沒有安全風險」都要被抓到，沒有別的安全提醒被改"
