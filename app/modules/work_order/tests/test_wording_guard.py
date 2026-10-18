"""
M5 AI 版的低信心措辭防護（docs/05 第 10 節第 2 點；組長 10/18 重審 #118、複查 #122）

v2 開發組審核（AI 協助、由組長確認）看到：上游低信心時，AI 把推測寫成標題裡的確定原因（「供應空氣溫度感測器偏差導致……」），
也把「報修沒回報安全疑慮」寫成「無特定安全風險」。防護不靠關鍵字（換個說法就漏掉，組長複查 #122），改用固定的組法：
- 上游低信心、缺資料、手冊證據不足時，標題一律是「設備 報修症狀，原因待確認」，80 字以內、症狀和「原因待確認」一定保留
- 安全提醒用可以核對的固定範本：規則版的 SOP 提醒＋依報修人有沒有回報安全疑慮（true／false／沒填）的固定一句，
  都寫「現場風險仍待確認」；模型自己寫的安全提醒不放進建議（原始輸出照存在 agent_trace）
- 記下防護版本和改了哪些欄位；規則版的警告（含安全疑慮）照樣保留

用合成資料（假的模型）和已提交的 v2 開發試跑結果檔；不叫真的模型、不碰鎖定組。

    pytest app/modules/work_order/tests/test_wording_guard.py -q
"""

import json
import re

import pytest

from app.modules.work_order import agent, baseline, real_compare
from app.modules.work_order.tests.conftest import agree
from app.modules.work_order.tests.test_agent import records

SENSOR = "supply_air_temperature_sensor_bias"
SUFFIX = "，原因待確認"
TEMPLATE_TITLE = f"RTU-03 二樓出風口的風是熱的{SUFFIX}"   # records() 的設備和報修症狀
CONCERN_NOTE = {True: "報修人回報有安全疑慮：請先依現場核准 SOP 隔離設備、確認現場風險後再檢查。",
                False: "報修資料未回報特定安全疑慮；現場風險仍待確認，請依現場核准 SOP 處理。",
                None: "報修資料沒有說明是否有安全疑慮；現場風險仍待確認，請依現場核准 SOP 處理。"}
# 只拿來檢查（不是防護的做法）：宣稱沒有風險的寫法
NO_RISK = re.compile(r"(無|沒有|未發現|不存在|並無)(任何|特定|明顯)?的?(安全)?(風險|危險|疑慮)|安全無虞|沒問題")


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


def with_intake(intake_changes, **upstream):
    """records() 再改 M1 報修的欄位（安全疑慮、設備描述、症狀……）。"""
    intake, fault, knowledge = records(**upstream)
    intake["data"] = {**intake["data"], **intake_changes}
    return intake, fault, knowledge


UNCERTAIN = {
    "低信心": dict(label=SENSOR, low_confidence=True),
    "手冊證據不足": dict(label=SENSOR, answer_status="insufficient_evidence"),
    "M3 判斷不出來": dict(label="unknown", low_confidence=True),
}


# ---------- 標題：低信心時一律用固定組法，不看模型寫了什麼 ----------

@pytest.mark.parametrize("title", ["供應空氣溫度感測器偏差導致溫度控制異常",           # 開發組 DEV-14、16
                                   "供應空氣溫度感測器偏差異常",                      # DEV-11：把推測當成問題本身
                                   "溫度探頭失準使室內早晚過冷",                      # 組長複查：同義寫法
                                   "回風讀值飄移，空調溫控失靈",
                                   "畫面溫度與現場溫度差異過大",                      # 只描述症狀的也一樣
                                   f"RTU-10 早晚過冷、中午降溫異常{SUFFIX}"])
@pytest.mark.parametrize("situation", UNCERTAIN)
def test_uncertain_upstream_title_is_always_asset_symptom_and_cause_pending(fake_model, situation, title):
    fake_model(model_says(title=title))
    suggestion = agent.suggest(*records(**UNCERTAIN[situation]))
    assert suggestion["suggested_title"] == TEMPLATE_TITLE
    assert "suggested_title" in suggestion["wording_guard"]["changed_fields"]
    assert title in suggestion["agent_trace"][-1]["raw_output"], "模型原始輸出照存"


def test_missing_asset_uses_the_symptom_only(fake_model):
    """缺設備（缺資料）：只寫報修症狀，不自己補設備。"""
    fake_model(model_says(title="溫度探頭失準使室內早晚過冷"))
    suggestion = agent.suggest(*with_intake({"asset_id": None, "asset_description": None}, label=SENSOR, low_confidence=True))
    assert "missing_upstream_data" in suggestion["warning_codes"]
    assert suggestion["suggested_title"] == f"二樓出風口的風是熱的{SUFFIX}"


def test_long_asset_description_never_squeezes_out_the_symptom(fake_model):
    """設備描述很長：標題 80 字以內，症狀和「原因待確認」完整保留，截短的是設備描述。"""
    long_asset = "位於二樓東側會議區天花板上方、靠近茶水間與影印室中間那台編號不明的大型空調箱" * 3
    fake_model(model_says(title="溫度探頭失準"))
    suggestion = agent.suggest(*with_intake({"asset_id": None, "asset_description": long_asset},
                                            label=SENSOR, low_confidence=True))
    title = suggestion["suggested_title"]
    assert len(title) <= agent.TITLE_MAX_LENGTH
    assert title.endswith(f"二樓出風口的風是熱的{SUFFIX}"), title
    assert title.startswith(long_asset[:10]), "設備描述留前面的部分"


def test_long_symptom_is_cut_but_keeps_cause_pending(fake_model):
    long_symptom = "早晚會過冷中午又降不下來而且" * 10
    fake_model(model_says(title="溫度探頭失準"))
    suggestion = agent.suggest(*with_intake({"symptom_summary": long_symptom}, label=SENSOR, low_confidence=True))
    title = suggestion["suggested_title"]
    assert len(title) <= agent.TITLE_MAX_LENGTH and title.endswith(SUFFIX)
    assert title.startswith(long_symptom[:20]), "症狀優先；放不下設備就不放"


def test_confident_and_grounded_upstream_keeps_the_model_title(fake_model):
    """上游有把握、手冊有依據：標題照模型寫的。"""
    fake_model(model_says(title="供應空氣溫度感測器偏差異常"))
    suggestion = agent.suggest(*records(label=SENSOR))
    assert suggestion["warning_codes"] == []
    assert suggestion["suggested_title"] == "供應空氣溫度感測器偏差異常"
    assert "suggested_title" not in suggestion["wording_guard"]["changed_fields"]


# ---------- 安全提醒：固定範本，依報修人有沒有回報安全疑慮 ----------

@pytest.mark.parametrize("claim", ["無特定安全風險，請依現場核准 SOP 處理。",          # 開發組 DEV-06、11、14、16
                                   "無明顯安全風險，請依現場核准 SOP 處理。",          # DEV-07
                                   "未發現任何安全風險",                              # 組長複查：同義寫法
                                   "現場安全無虞，可直接作業",
                                   "確認風門連桿前先上鎖掛牌"])                       # 一般提醒也一樣不放（固定範本）
@pytest.mark.parametrize("concern", [True, False, None])
@pytest.mark.parametrize("upstream", [dict(label=SENSOR), dict(label=SENSOR, low_confidence=True)])
def test_safety_notes_are_the_fixed_template(fake_model, claim, concern, upstream):
    fake_model(model_says(safety_notes=[claim]))
    suggestion = agent.suggest(*with_intake({"safety_concern": concern}, **upstream))
    assert suggestion["safety_notes"] == baseline.SAFETY_NOTES + [CONCERN_NOTE[concern]], "規則版 SOP＋固定一句"
    assert not any(NO_RISK.search(note) for note in suggestion["safety_notes"])
    assert claim in suggestion["agent_trace"][-1]["raw_output"], "模型原始輸出照存"


def test_reported_safety_concern_is_never_turned_into_not_reported(fake_model):
    """報修人回報有安全疑慮：不能寫成「未回報」；規則版的安全疑慮警告和優先級照樣保留。"""
    fake_model(model_says(safety_notes=["無特定安全風險"]))
    suggestion = agent.suggest(*with_intake({"safety_concern": True}, label=SENSOR))
    assert not any("未回報" in note or "沒有說明" in note for note in suggestion["safety_notes"])
    assert CONCERN_NOTE[True] in suggestion["safety_notes"]
    assert "safety_concern" in suggestion["warning_codes"]
    assert baseline.WARNING_MESSAGES["safety_concern"] in suggestion["warnings"]
    assert suggestion["suggested_priority"] == "critical"


def test_safety_template_text_is_fixed_and_checkable():
    """範本是固定的三句（可以逐字核對），每一句都說要依核准 SOP、不說沒有風險。"""
    assert agent.SAFETY_CONCERN_NOTES == CONCERN_NOTE
    assert all("SOP" in note and not NO_RISK.search(note) for note in CONCERN_NOTE.values())
    assert "現場風險仍待確認" in CONCERN_NOTE[False] and "現場風險仍待確認" in CONCERN_NOTE[None]


# ---------- 版本與範圍 ----------

def test_guard_version_is_recorded_and_prompt_is_unchanged(fake_model):
    fake_model(agree)
    suggestion = agent.suggest(*records())
    assert suggestion["wording_guard"]["version"] == agent.WORDING_GUARD_VERSION == "m5-wording-guard-v2"
    assert suggestion["prompt_version"] == "m5-agent-prompt-v2", "提示詞沒改，防護是模型輸出之後的固定組法"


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
    run = json.loads((real_compare.OUTPUT_DIR / "20261013T155252Z_real_development.json").read_text(encoding="utf-8"))
    for row in run["cases"]:
        result = row["results"]["llm"]
        if result.get("fallback_used") or not result.get("agent_trace"):
            continue
        yield (row["comparison_case_id"], row["upstream"]["m1_fields"], result["warning_codes"],
               json.loads(result["agent_trace"][-1]["raw_output"]))


def test_guard_on_v2_development_fixes_every_reviewed_wording_problem():
    cases = list(v2_development_outputs())
    assert len(cases) == 19
    titles_changed = set()
    for case, intake, codes, output in cases:
        title = agent.guard_title(output["suggested_title"], intake, codes)
        notes = agent.guard_safety_notes(intake)
        if title != output["suggested_title"]:
            titles_changed.add(case)
        if agent.UNCERTAIN_CODES & set(codes):
            assert title.endswith(SUFFIX) and len(title) <= agent.TITLE_MAX_LENGTH, (case, title)
        assert notes == [CONCERN_NOTE[intake.get("safety_concern")]], (case, notes)
    assert REVIEWED_TITLES <= titles_changed, "審核改掉的 3 個標題都要改成固定組法"
    claimed = {case for case, _, _, output in cases if any(NO_RISK.search(note) for note in output["safety_notes"])}
    assert REVIEWED_SAFETY <= claimed, "審核改掉的 6 份，模型原本確實宣稱沒有風險（範本已取代）"
