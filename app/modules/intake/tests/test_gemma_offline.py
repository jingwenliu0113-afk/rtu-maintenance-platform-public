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
