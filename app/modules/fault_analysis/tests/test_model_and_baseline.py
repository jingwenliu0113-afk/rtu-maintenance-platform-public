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
