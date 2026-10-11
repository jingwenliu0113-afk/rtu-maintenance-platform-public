"""規則版、特徵、模型解釋可驗證性。"""

import json

import numpy as np
import pytest

from app.modules.fault_analysis import baseline
from app.modules.fault_analysis.features import FEATURE_NAMES, NotEnoughOperation, compute_features, to_vector
from app.modules.fault_analysis.model import ARTIFACT_DIR, forest_contributions, load_model
from app.modules.fault_analysis.quality import check_quality

from .conftest import make_window, needs_model


def features_of(window):
    return compute_features(check_quality(window).series)


def test_features_are_complete_and_finite():
    features = features_of(make_window(damper=None))
    assert list(features) == FEATURE_NAMES
    assert np.isfinite(to_vector(features)).all()


def test_fan_off_raises_not_enough_operation():
    window = make_window()
    for row in window:
        row["fan_status"] = 0
    with pytest.raises(NotEnoughOperation):
        features_of(window)


def test_baseline_stuck_damper_rule():
    result = baseline.classify(features_of(make_window(damper=50.0)))
    assert result.label == "oa_damper_stuck" and result.rule == "R1"
    assert len(result.evidence) >= 3


def test_baseline_rules_are_versioned_and_fitted_on_train():
    rules = baseline.load_rules()
    assert rules["version"].startswith("rule-baseline")
    assert rules["fitted_on"] == "train"


def test_missing_or_broken_rules_fail_loudly(tmp_path):
    """門檻檔有問題時要明確失敗，不可以默默改用未驗證的預設值。"""
    broken = tmp_path / "rules.json"
    broken.write_text("{\"version\": \"x\"}", encoding="utf-8")
    for path in (tmp_path / "missing.json", broken):
        with pytest.raises(baseline.RulesUnavailable):
            baseline.load_rules(path)


def test_model_manifest_never_used_test():
    path = ARTIFACT_DIR / "model_manifest.json"
    if not path.exists():
        pytest.skip("還沒訓練")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert manifest["test_used"] is False
    assert manifest["calibration"]["fitted_on"] == "validation"
    assert manifest["abstention"]["fitted_on"] == "validation"


@needs_model
def test_contributions_add_up_to_model_probability():
    """判斷依據可驗證：bias＋各特徵貢獻 = Random Forest 輸出的機率。"""
    bundle = load_model()
    x = to_vector(features_of(make_window(damper=None)))
    bias, contributions = forest_contributions(bundle.forest, x)
    expected = bundle.forest.predict_proba(x.reshape(1, -1))[0]
    assert np.allclose(bias + contributions.sum(axis=0), expected, atol=1e-6)


@needs_model
def test_model_loads_on_cpu_and_matches_feature_list():
    bundle = load_model()
    assert bundle.feature_names == FEATURE_NAMES
    assert set(bundle.classes) == {"normal", "oa_damper_stuck", "incorrect_economizer_setpoint",
                                   "supply_air_temperature_sensor_bias"}
    assert 0 < bundle.confidence_threshold <= 1


def test_unobservable_rule_only_blocks_normal_vs_economizer():
    from app.modules.fault_analysis.service import unobservable_reason

    warm = {"econ_should_open_ratio": 0.0, "damper_open_when_should_close": 0.0}
    assert unobservable_reason(warm, "normal")
    assert unobservable_reason(warm, "incorrect_economizer_setpoint")
    assert unobservable_reason(warm, "oa_damper_stuck") is None
    assert unobservable_reason(warm, "supply_air_temperature_sensor_bias") is None
    cold = {"econ_should_open_ratio": 0.4, "damper_open_when_should_close": -1.0}
    assert unobservable_reason(cold, "normal") is None
    opened_when_warm = {"econ_should_open_ratio": 0.0, "damper_open_when_should_close": 0.3}
    assert unobservable_reason(opened_when_warm, "incorrect_economizer_setpoint") is None


def test_partial_missing_cooling_call_keeps_features_finite():
    window = make_window(damper=None)
    for row in window[::10]:
        row["cooling_call"] = None                                   # 10% 缺值，品質檢查允許
    report = check_quality(window)
    assert report.passed
    assert np.isfinite(to_vector(compute_features(report.series))).all()


def _analyze(window):
    from app.modules.fault_analysis import service

    return service.analyze("case", "dataset", "window", window, [])


@needs_model
def test_evidence_says_it_explains_the_uncalibrated_model_for_the_output_class():
    """組長 10/5：AI 的類別用校準後機率，依據是校準前模型 → 標示清楚，數字可驗證（10/7 起放在 AI 對照裡）。"""
    from app.modules.fault_analysis.quality import QUALITY_RULES

    window = make_window(damper=None)
    record = _analyze(window)
    explanation = record["ai_comparison"]["explanation"]
    bundle = load_model()
    x = to_vector(compute_features(check_quality(window).series, min_rows=QUALITY_RULES["min_rows"]))
    calibrated = bundle.calibrator.predict_proba(x.reshape(1, -1))[0]
    uncalibrated = bundle.forest.predict_proba(x.reshape(1, -1))[0]
    output_label = bundle.classes[int(np.argmax(calibrated))]
    index = list(bundle.forest.classes_).index(output_label)
    assert explanation["explains"] == "uncalibrated_random_forest"
    assert explanation["explained_label"] == output_label, "依據要對應 AI 輸出（校準後）的類別"
    assert explanation["uncalibrated_probability"] == pytest.approx(uncalibrated[index], abs=1e-4)
    assert explanation["calibrated_probability"] == pytest.approx(calibrated.max(), abs=1e-4)
    assert explanation["same_class_before_and_after_calibration"] == (
        bundle.forest.classes_[int(np.argmax(uncalibrated))] == output_label)
    assert any("校準前" in line for line in explanation["limitations"])
    features = [e for e in record["evidence"] if e.get("source") == "ai_comparison"]
    assert features and all("校準前的模型" in e["summary"] for e in features)
    assert features == record["ai_comparison"]["evidence"]


@needs_model
def test_calibration_changing_the_class_is_flagged_in_the_ai_comparison(monkeypatch):
    """AI 校準後的類別和校準前不同時：AI 對照的類別、信心照舊，explanation 標明對不上（頁面在 AI 對照區顯示警告）。"""
    from dataclasses import replace

    from app.modules.fault_analysis import service

    window = make_window(damper=None)
    bundle = load_model()
    x = to_vector(features_of(window)).reshape(1, -1)
    raw_top = str(bundle.forest.classes_[int(np.argmax(bundle.forest.predict_proba(x)[0]))])
    # 選一個「看不出來就不判斷」規則管不到、又跟校準前不同的類別，讓校準後信心夠高
    target = next(c for c in ("oa_damper_stuck", "supply_air_temperature_sensor_bias") if c != raw_top)

    class ForcedCalibrator:
        def predict_proba(self, rows):
            return np.array([[0.94 if c == target else 0.02 for c in bundle.classes]] * len(rows))

    monkeypatch.setattr(service, "load_model", lambda path: replace(bundle, calibrator=ForcedCalibrator()))
    ai = _analyze(window)["ai_comparison"]
    assert ai["label"] == target and ai["confidence"] == 0.94
    assert ai["explanation"]["same_class_before_and_after_calibration"] is False
    assert ai["explanation"]["uncalibrated_top_label"] == raw_top


@needs_model
def test_envelope_carries_the_explanation():
    from app.modules.fault_analysis import service

    envelope = service.to_envelope(_analyze(make_window(damper=None)), [])
    assert envelope.data["explanation"]["explains"] == "rule_baseline", "正式判斷是規則版"
    assert envelope.data["ai_comparison"]["explanation"]["explains"] == "uncalibrated_random_forest"
    old = {**_analyze(make_window(damper=None)), "explanation": None}
    del old["ai_comparison"]                                    # 10/7 切換前存的分析沒有這兩個欄位
    data = service.to_envelope(old, []).data
    assert data["explanation"] is None and data["ai_comparison"] is None
