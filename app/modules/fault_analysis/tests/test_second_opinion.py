"""
正式判斷改用規則版、AI 當第二意見（REPORT 6.1 第 5 條；組長 10/7，locked test 後）。

- 正式標籤＝規則版的判斷，信心是 null；AI 每次照算，四類機率、前兩名、判斷依據放在 data.ai_comparison
- 兩個方法判斷不一樣，或 AI 沒把握（低信心、看不出來）時：low_confidence 與 needs_human_review 都是 true，原因寫進 warnings
- 資料品質不合格照舊回 unknown；模型、特徵、品質規則、校準、門檻都不改
"""

from dataclasses import replace

import numpy as np
import pytest

from app.modules.fault_analysis import baseline, service
from app.modules.fault_analysis.domain import KNOWN_LABELS, LABEL_NAMES_ZH
from app.modules.fault_analysis.model import load_model

from .conftest import make_window, needs_model

DAMPER, BIAS, NORMAL, ECON = ("oa_damper_stuck", "supply_air_temperature_sensor_bias", "normal",
                              "incorrect_economizer_setpoint")


def control(monkeypatch, rule_label: str, ai: dict[str, float], warm: bool = False) -> None:
    """規則版固定判 rule_label；AI 校準後機率固定為 ai；warm=True 時「看不出來」條件成立。"""
    original_classify = baseline.classify
    monkeypatch.setattr(service.baseline, "classify",
                        lambda features, rules=None: replace(original_classify(features, rules), label=rule_label))
    bundle = load_model()

    class ForcedCalibrator:
        def predict_proba(self, rows):
            return np.array([[ai.get(c, 0.0) for c in bundle.classes]] * len(rows))

    monkeypatch.setattr(service, "load_model", lambda path: replace(bundle, calibrator=ForcedCalibrator()))
    if warm:
        monkeypatch.setattr(service, "unobservable_reason",
                            lambda features, label: "看不出來" if label in (NORMAL, ECON) else None)


def analyze():
    return service.analyze("case", "dataset", "window", make_window(), [])


def confident(label: str) -> dict[str, float]:
    return {c: (0.94 if c == label else 0.02) for c in KNOWN_LABELS}


@needs_model
def test_formal_label_comes_from_rules_and_confidence_is_null(monkeypatch):
    control(monkeypatch, DAMPER, confident(DAMPER))
    record = analyze()
    assert record["label"] == DAMPER and record["method"] == "rule_based"
    assert record["model_version"] == baseline.load_rules()["version"]
    assert record["confidence"] is None and record["class_probabilities"] is None, "規則版沒有機率，不虛構信心"
    assert record["low_confidence"] is False and record["needs_human_review"] is False
    assert record["status"] == "success"


@needs_model
def test_ai_comparison_carries_probabilities_top2_and_evidence(monkeypatch):
    control(monkeypatch, DAMPER, confident(DAMPER))
    ai = analyze()["ai_comparison"]
    assert ai["label"] == DAMPER and ai["confidence"] == pytest.approx(0.94)
    assert set(ai["class_probabilities"]) == set(KNOWN_LABELS)
    assert [item["label"] for item in ai["top2"]][0] == DAMPER and len(ai["top2"]) == 2
    assert len([e for e in ai["evidence"] if e["type"] == "model_feature"]) >= 3
    assert ai["explanation"]["explains"] == "uncalibrated_random_forest"
    assert ai["abstained"] is False and ai["model_version"]


@needs_model
def test_disagreement_sets_low_confidence_and_explains_why(monkeypatch):
    control(monkeypatch, BIAS, confident(DAMPER))
    record = analyze()
    assert record["label"] == BIAS, "正式標籤仍是規則版的判斷"
    assert record["low_confidence"] is True and record["needs_human_review"] is True
    assert record["status"] == "partial"
    message = " ".join(record["warnings"])
    assert f"規則版判{LABEL_NAMES_ZH[BIAS]}" in message and LABEL_NAMES_ZH[DAMPER] in message and "請人工確認" in message


@needs_model
def test_unsure_ai_sets_low_confidence_even_when_labels_agree(monkeypatch):
    ai = {BIAS: 0.51, DAMPER: 0.17, NORMAL: 0.16, ECON: 0.16}          # 低於拒答門檻 0.60
    control(monkeypatch, BIAS, ai)
    record = analyze()
    assert record["label"] == BIAS
    assert record["ai_comparison"]["abstained"] is True
    assert record["low_confidence"] is True and record["needs_human_review"] is True
    assert f"規則版判{LABEL_NAMES_ZH[BIAS]}，AI 沒把握（0.51）" in " ".join(record["warnings"])


@needs_model
def test_ai_that_cannot_tell_counts_as_unsure(monkeypatch):
    control(monkeypatch, DAMPER, confident(NORMAL), warm=True)
    record = analyze()
    assert record["label"] == DAMPER
    assert record["ai_comparison"]["abstained"] is True
    assert record["low_confidence"] is True and record["needs_human_review"] is True


@needs_model
def test_rule_label_that_cannot_be_told_apart_still_abstains(monkeypatch):
    """規則版判 normal／Economizer、但這段時間物理上分不出來：照舊回 unknown（看不出來規則對兩個方法都適用）。"""
    control(monkeypatch, NORMAL, confident(NORMAL), warm=True)
    record = analyze()
    assert record["label"] == "unknown" and record["status"] == "needs_review"
    assert record["low_confidence"] is True and record["needs_human_review"] is True
    assert record["ai_comparison"] is not None


@needs_model
def test_model_unavailable_keeps_rule_label_without_second_opinion(monkeypatch, tmp_path):
    monkeypatch.setenv("M3_MODEL_PATH", str(tmp_path / "missing.pkl"))
    record = analyze()
    assert record["method"] == "fallback_rule_based" and record["ai_comparison"] is None
    assert record["label"] != "unknown" or record["abstention_reason"]
    assert record["low_confidence"] is True and record["needs_human_review"] is True
    assert any("AI 對照無法使用" in w for w in record["warnings"])


@needs_model
def test_rules_unavailable_stops_formal_judgement_but_shows_ai(monkeypatch, tmp_path):
    monkeypatch.setenv("M3_RULES_PATH", str(tmp_path / "missing.json"))
    record = analyze()
    assert record["label"] == "unknown" and record["status"] == "needs_review"
    assert record["low_confidence"] is True and record["needs_human_review"] is True
    assert record["ai_comparison"] is not None, "AI 對照仍然顯示，但只供參考"
    assert any("規則版" in w and "無法使用" in w for w in record["warnings"])


@needs_model
def test_envelope_shows_null_confidence_and_labels_evidence_sources(monkeypatch):
    control(monkeypatch, DAMPER, confident(DAMPER))
    envelope = service.to_envelope(analyze(), [])
    assert envelope.confidence is None
    assert envelope.data["ai_comparison"]["label"] == DAMPER
    assert envelope.data["class_probabilities"] is None
    sources = {item.model_dump().get("source") for item in envelope.evidence if item.type == "model_feature"}
    assert sources == {"rule_baseline", "ai_comparison"}, "正式依據與 AI 對照的依據都要標明來源"
