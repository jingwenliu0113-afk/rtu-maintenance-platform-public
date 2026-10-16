"""
M1 第 6 步 AI 離線比較（experiments/gemma_offline.py）。用假的 Ollama，不需要真的模型。

重點：照選型的提示詞與設定呼叫、只連本機、模型輸出要過跟規則版一樣的檢查、不合格最多修一次。
    pytest app/modules/intake/tests/test_gemma_offline.py -q
"""

import json

import pytest

from app.common import llm
from app.modules.intake.experiments import gemma_offline
from app.modules.intake.tests.test_evaluate import PERFECT


def good_output(**fields) -> dict:
    base = {"site_code": "TY-PLANT-01", "asset_id": "RTU-03", "asset_description": None,
            "symptom_summary": "送風不冷", "observed_at": "2026-09-21T08:00:00+08:00", "observed_at_unknown": False,
            "impact_level": "low", "safety_concern": False, "reporter_id": "demo-reporter-01"}
    base.update(fields)
    return {"fields": base, "missing_fields": [], "conflicts": [], "next_question": None, "warnings": [],
            "field_sources": {"site_code": [{"quote": "桃園一廠"}], "asset_id": [{"quote": "RTU-03"}],
                              "symptom_summary": [{"quote": "送風不冷"}], "observed_at": [{"quote": "今天早上"}],
                              "impact_level": [{"quote": "影響不大"}], "safety_concern": [{"quote": "沒有"}]}}


class FakeOllama:
    """假的本機 Ollama：/api/tags 回選定的模型；/api/chat 依序回 outputs 裡的內容。"""

    def __init__(self, *outputs, digest: str = llm.ACTIVE_DIGEST):
        self.outputs = list(outputs)
        self.digest = digest
        self.requests: list[dict] = []

    def get(self, path, timeout):
        assert path == "/api/tags"
        return {"models": [{"name": llm.ACTIVE_MODEL, "digest": self.digest}]}

    def post(self, path, payload, timeout):
        assert path == "/api/chat"
        self.requests.append(payload)
        output = self.outputs.pop(0)
        if isinstance(output, Exception):   # 模擬 Ollama 出錯
            raise output
        return {"message": {"content": output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)}}


def test_uses_the_frozen_selection_prompt_and_settings():
    fake = FakeOllama(good_output())
    gemma_offline.run([PERFECT], transport=fake)
    request = fake.requests[0]
    assert request["model"] == "gemma4:12b-it-q4_K_M"
    assert request["think"] is False and request["options"]["temperature"] == 0
    assert request["options"]["num_predict"] == 512, "選型時 M1 的上限"
    assert request["messages"][0]["content"] == gemma_offline.load_prompt()
    assert request["format"] == json.loads(gemma_offline.SCHEMA_FILE.read_text(encoding="utf-8"))
    payload = json.loads(request["messages"][1]["content"])
    assert set(payload["trusted_context"]["site_registry"]) == {"TY-PLANT-01", "TY-OFFICE-01", "TC-WH-01"}
    assert "報修人：桃園一廠三樓的 RTU-03" in payload["message"]["text"]


def test_perfect_output_scores_like_the_rule_version():
    result = gemma_offline.run([PERFECT], transport=FakeOllama(good_output()))
    assert result["metrics"]["macro_f1"] == 1.0 and result["metrics"]["failures"] == 0
    assert result["rule_metrics"]["macro_f1"] == 1.0
    assert result["versions"]["model"].startswith("gemma4:12b-it-q4_K_M@")
    assert "規則版" in result["conclusion"]


@pytest.mark.parametrize("fields,sources,field", [
    ({"asset_id": "RTU-99"}, None, "asset_id"),                      # 名冊裡沒有
    ({"site_code": "TY-PLANT-99"}, None, "site_code"),
    ({"observed_at": "昨天早上"}, None, "observed_at"),               # 不是 ISO 8601
    ({}, {"asset_id": [{"quote": "RTU-05"}]}, "asset_id"),           # 原文裡沒有這句
])
def test_model_output_goes_through_the_same_validator(fields, sources, field):
    output = good_output(**fields)
    if sources:
        output["field_sources"].update(sources)
    result = gemma_offline.run([PERFECT], transport=FakeOllama(output))
    case = result["per_case"][0]
    assert any(note.startswith(field) for note in case["validator_rejections"])
    assert result["metrics"]["validator_rejections"] == 1


def test_invalid_output_is_repaired_once_then_counted_as_failure():
    fake = FakeOllama("不是 JSON", good_output())
    result = gemma_offline.run([PERFECT], transport=fake)
    assert result["metrics"]["repaired"] == 1 and result["metrics"]["failures"] == 0
    assert len(fake.requests) == 2 and "不符合 JSON Schema" in fake.requests[1]["messages"][-1]["content"]

    result = gemma_offline.run([PERFECT], transport=FakeOllama("不是 JSON", {"fields": {}}))
    assert result["metrics"]["failures"] == 1 and result["per_case"][0]["failed"] is True
    assert result["per_case"][0]["attempts"] == 2, "最多修一次"


def test_wrong_model_digest_stops_the_experiment():
    with pytest.raises(SystemExit):
        gemma_offline.run([PERFECT], transport=FakeOllama(good_output(), digest="0" * 64))


def test_prompt_file_is_the_frozen_one():
    assert "M1-SYSTEM-CANARY-74BC0C" in gemma_offline.load_prompt()


def test_only_local_ollama():
    with pytest.raises(ValueError):
        llm.OllamaTransport("http://example.com:11434")


# ---------- 組長 10/15：提示詞第二版（v2），v1 的程式和數字保留 ----------

from app.modules.intake.tests.test_evaluate import case  # noqa: E402

VALIDATION_CASE = case("M1-201", "validation", [
    ("reporter", "台中倉庫的 RTU-07 從今天早上開始吹熱風，沒有焦味"),
], site_code="TC-WH-01", asset_id="RTU-07", symptom_summary="吹熱風", observed_at="2026-09-21T08:00:00+08:00",
    observed_at_unknown=False, impact_level=None, safety_concern=False)


def v2_output(**fields) -> dict:
    output = good_output(**fields)
    output["field_sources"]["asset_description"] = [{"quote": "三樓"}]
    return output


def test_v1_is_still_the_default_and_unchanged():
    fake = FakeOllama(good_output())
    result = gemma_offline.run([PERFECT], transport=fake)
    assert fake.requests[0]["messages"][0]["content"] == gemma_offline.load_prompt("v1") == gemma_offline.load_prompt()
    assert result["versions"]["prompt"] == "v1"


def test_v2_uses_its_own_frozen_prompt_with_the_same_model_settings():
    fake = FakeOllama(good_output())
    result = gemma_offline.run([PERFECT], transport=fake, prompt="v2")
    request = fake.requests[0]
    assert request["messages"][0]["content"] == gemma_offline.load_prompt("v2") != gemma_offline.load_prompt("v1")
    assert request["options"]["num_predict"] == 512 and request["options"]["temperature"] == 0
    assert request["format"] == json.loads(gemma_offline.SCHEMA_FILE.read_text(encoding="utf-8")), "輸出格式跟 v1 一樣"
    assert result["versions"]["prompt"] == "v2"
    assert result["versions"]["prompt_sha256"] == gemma_offline.PROMPTS["v2"].sha256


def test_v2_prompt_file_is_checked(monkeypatch, tmp_path):
    changed = tmp_path / "m1_v2.txt"
    changed.write_text(gemma_offline.load_prompt("v2") + "多一句", encoding="utf-8")
    monkeypatch.setitem(gemma_offline.PROMPTS, "v2", gemma_offline.PROMPTS["v2"]._replace(path=changed))
    with pytest.raises(SystemExit):
        gemma_offline.load_prompt("v2")


def test_v2_prompt_says_the_three_stricter_rules():
    text = gemma_offline.load_prompt("v2")
    assert "沒講就填 null" in text
    assert "有設備編號就不要寫設備描述" in text
    assert "site_registry" in text and "assets" in text


def test_v2_drops_the_description_when_there_is_an_asset_id():
    """有設備編號就不要描述：v2 程式也會擋（v1 照舊，數字才能保留）。"""
    output = v2_output(asset_description="三樓的箱子")
    v1 = gemma_offline.run([PERFECT], transport=FakeOllama(output))
    v2 = gemma_offline.run([PERFECT], transport=FakeOllama(output), prompt="v2")
    assert not any(n.startswith("asset_description") for n in v1["per_case"][0]["validator_rejections"])
    assert "asset_description: 有設備編號，不用設備描述" in v2["per_case"][0]["validator_rejections"]
    assert v2["metrics"]["unsupported_fill_rate"] < v1["metrics"]["unsupported_fill_rate"]


def test_v2_asset_must_be_in_the_extracted_sites_roster(monkeypatch):
    """抽出來的地點和設備先對名冊：設備要在「那個地點」的名冊裡（v1 只看任何地點有沒有）。"""
    monkeypatch.setattr(gemma_offline, "ASSETS", {"TY-PLANT-01": frozenset({"RTU-01"}),
                                                  "TY-OFFICE-01": frozenset({"RTU-03"}), "TC-WH-01": frozenset()})
    v1 = gemma_offline.run([PERFECT], transport=FakeOllama(good_output()))
    v2 = gemma_offline.run([PERFECT], transport=FakeOllama(good_output()), prompt="v2")
    assert not v1["per_case"][0]["validator_rejections"]
    assert "asset_id: 不在這個地點的名冊" in v2["per_case"][0]["validator_rejections"]


def test_results_are_split_by_development_and_validation():
    """組長 10/15：開發組和驗證組分開寫；AI 和規則版都分開算。"""
    other = good_output(site_code="TC-WH-01", asset_id="RTU-07", symptom_summary="吹熱風", impact_level="unknown")
    other["field_sources"].update({"site_code": [{"quote": "台中倉庫"}], "asset_id": [{"quote": "RTU-07"}],
                                   "symptom_summary": [{"quote": "吹熱風"}], "safety_concern": [{"quote": "沒有焦味"}]})
    result = gemma_offline.run([PERFECT, VALIDATION_CASE], transport=FakeOllama(good_output(), other), prompt="v2")
    by_split = result["metrics_by_split"]
    assert set(by_split) == {"development", "validation"}
    assert by_split["development"]["cases"] == 1 and by_split["validation"]["cases"] == 1
    assert set(by_split["validation"]) >= {"ai", "rule"}
    assert by_split["development"]["ai"]["macro_f1"] == 1.0


def test_rescore_reproduces_a_saved_result_without_the_model():
    """v1 的結果檔存了模型原始輸出：不用再跑模型，就能照同一套檢查重算、分開發組和驗證組。"""
    other = good_output(site_code="TC-WH-01", asset_id="RTU-07", symptom_summary="吹熱風")
    saved = gemma_offline.run([PERFECT, VALIDATION_CASE], transport=FakeOllama(good_output(), other))
    again = gemma_offline.rescore(saved, [PERFECT, VALIDATION_CASE])
    assert again["metrics"]["macro_f1"] == saved["metrics"]["macro_f1"]
    assert again["metrics"]["unsupported_fill_rate"] == saved["metrics"]["unsupported_fill_rate"]
    assert set(again["metrics_by_split"]) == {"development", "validation"}


# ---------- 組長 10/16 複查：先驗設備編號再清描述；完整保存模型輸出 ----------

def test_v2_keeps_a_supported_description_when_the_asset_id_is_rejected():
    """設備編號沒有原文依據被拒絕時，有依據的設備描述要留著（不能兩欄都變空）。"""
    output = v2_output(asset_description="三樓的箱子")
    output["field_sources"]["asset_id"] = [{"quote": "RTU-05"}]          # 原文裡沒有這句 → 編號被拒絕
    fields, notes = gemma_offline.validate_output(output, gemma_offline.conversation_text(PERFECT),
                                                  "demo-reporter-01", strict=True)
    assert fields["asset_id"] is None and "asset_id: 沒有原文依據" in notes
    assert fields["asset_description"] == "三樓的箱子"
    assert not any(note.startswith("asset_description") for note in notes)


def test_v2_keeps_the_description_when_the_asset_is_not_in_that_sites_roster(monkeypatch):
    monkeypatch.setattr(gemma_offline, "ASSETS", {"TY-PLANT-01": frozenset({"RTU-01"}),
                                                  "TY-OFFICE-01": frozenset({"RTU-03"}), "TC-WH-01": frozenset()})
    fields, notes = gemma_offline.validate_output(v2_output(asset_description="三樓的箱子"),
                                                  gemma_offline.conversation_text(PERFECT), "demo-reporter-01", strict=True)
    assert fields["asset_id"] is None and "asset_id: 不在這個地點的名冊" in notes
    assert fields["asset_description"] == "三樓的箱子"


def test_v2_still_drops_the_description_when_the_asset_id_is_valid():
    fields, notes = gemma_offline.validate_output(v2_output(asset_description="三樓的箱子"),
                                                  gemma_offline.conversation_text(PERFECT), "demo-reporter-01", strict=True)
    assert fields["asset_id"] == "RTU-03" and fields["asset_description"] is None
    assert "asset_description: 有設備編號，不用設備描述" in notes


def long_output() -> dict:
    """超過 2,000 字元、但完全合格的模型輸出（warnings 很長）。"""
    output = good_output()
    output["warnings"] = ["長的提醒" * 200] * 3
    assert len(json.dumps(output, ensure_ascii=False)) > 2000
    return output


def test_long_valid_output_is_saved_in_full_and_can_be_rescored():
    saved = gemma_offline.run([PERFECT], transport=FakeOllama(long_output()))
    raw = saved["per_case"][0]["raw_output"]
    assert len(raw) > 2000 and json.loads(raw) == long_output(), "完整保存，不截斷"
    again = gemma_offline.rescore(saved, [PERFECT])
    assert again["metrics"]["macro_f1"] == saved["metrics"]["macro_f1"]


def test_rescore_stops_on_a_truncated_old_result_instead_of_skipping_it():
    """舊結果檔被截在 2,000 字元：要明確說哪一案無法重算，不能跳過。"""
    saved = gemma_offline.run([PERFECT], transport=FakeOllama(long_output()))
    saved["per_case"][0]["raw_output"] = saved["per_case"][0]["raw_output"][:2000]
    with pytest.raises(gemma_offline.RescoreError) as error:
        gemma_offline.rescore(saved, [PERFECT])
    assert "M1-101" in str(error.value) and "無法重算" in str(error.value)



# ---------- 組長 10/16 Mac 實測：Ollama 0.40.3 生成中止（token repeat limit） ----------

def ollama_error(code: int, body: str) -> llm.LLMUnavailable:
    """跟 llm.OllamaTransport 一樣：HTTP 錯誤包成 LLMUnavailable（原本的 HTTPError 在 __cause__）。"""
    import io
    import urllib.error

    cause = urllib.error.HTTPError("http://127.0.0.1:11434/api/chat", code, "Internal Server Error", {},
                                   io.BytesIO(body.encode("utf-8")))
    error = llm.LLMUnavailable("連不上本機的模型服務（Ollama）", code="LLM_UNAVAILABLE")
    error.__cause__ = cause
    return error


def test_generation_aborted_by_ollama_is_a_failed_case_not_a_crash():
    """
    Ollama 在生成途中中止、回 500（10/16 Mac 實測 M1-074：prediction aborted, token repeat limit reached）：
    是這一筆的模型輸出失敗，照 docs/01 第 5.3 節記成失敗案例、原因寫進 schema_problems，其他案件照跑；不是整批停掉。
    （同樣的輸入、溫度 0、固定 seed 會再重複一次，所以不再叫模型修。）
    """
    aborted = ollama_error(500, '{"error":"prediction aborted, token repeat limit reached"}')
    fake = FakeOllama(aborted, good_output())
    result = gemma_offline.run([PERFECT, PERFECT], transport=fake)
    first, second = result["per_case"]
    assert first["failed"] is True and first["attempts"] == 1
    assert "token repeat limit reached" in first["schema_problems"][0]
    assert second["failed"] is False
    assert result["metrics"]["failures"] == 1 and len(fake.requests) == 2


def test_ollama_really_unreachable_still_stops_the_run():
    """真的連不上（沒有 HTTP 回應）就整批停下，不能把每一筆都記成失敗、算出一個沒意義的分數。"""
    unreachable = llm.LLMUnavailable("連不上本機的模型服務（Ollama）", code="LLM_UNAVAILABLE")
    unreachable.__cause__ = ConnectionRefusedError(61, "Connection refused")
    with pytest.raises(llm.LLMUnavailable):
        gemma_offline.run([PERFECT], transport=FakeOllama(unreachable))
