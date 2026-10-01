"""規則版與特徵。"""

import numpy as np
import pytest

from app.modules.fault_analysis import baseline
from app.modules.fault_analysis.features import FEATURE_NAMES, NotEnoughOperation, compute_features, to_vector
from app.modules.fault_analysis.quality import check_quality

from .conftest import make_window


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


def test_partial_missing_cooling_call_keeps_features_finite():
    window = make_window(damper=None)
    for row in window[::10]:
        row["cooling_call"] = None                                   # 10% 缺值，品質檢查允許
    report = check_quality(window)
    assert report.passed
    assert np.isfinite(to_vector(compute_features(report.series))).all()
