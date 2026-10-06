"""evaluate.py 的參考指標（組長 10/7 要求，跑 test 之前登記；不用來選正式方法、不跟門檻比）。"""

import json
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("pandas")

from app.modules.fault_analysis.pipeline import evaluate  # noqa: E402

CLASSES = ["incorrect_economizer_setpoint", "normal", "oa_damper_stuck", "supply_air_temperature_sensor_bias"]
VALIDATION_METRICS = Path(evaluate.REPORT_DIR) / "validation" / "metrics.json"


def test_top2_counts_ties_both_ways():
    proba = np.array([
        [0.1, 0.6, 0.2, 0.1],     # 真實 oa_damper_stuck 第二名 → 命中
        [0.4, 0.3, 0.2, 0.1],     # 真實 oa_damper_stuck 第三名 → 沒命中
        [0.5, 0.25, 0.25, 0.0],   # 真實 oa_damper_stuck 和 normal 同分搶第二名 → 保守不算、寬鬆算
    ])
    y = np.array(["oa_damper_stuck"] * 3)
    out = evaluate.top2_hits(proba, y, CLASSES)
    assert out["hit_rate_conservative"] == pytest.approx(1 / 3)
    assert out["hit_rate_optimistic"] == pytest.approx(2 / 3)
    assert out["windows_affected_by_ties"] == 1


def test_macro_f1_only_averages_classes_that_appear():
    y_true = np.array(["normal", "normal", "oa_damper_stuck"])
    y_pred = np.array(["normal", "normal", "oa_damper_stuck"])
    assert evaluate.macro_f1_present(y_true, y_pred) == 1.0     # 沒出現的兩類不會把平均拉成 0.5
    assert evaluate.macro_f1_present(np.array([]), np.array([])) is None


def test_subset_scores_handle_empty_and_report_per_class():
    assert evaluate.subset_scores(np.array([]), np.array([]))["windows"] == 0
    out = evaluate.subset_scores(np.array(["normal", "oa_damper_stuck"]), np.array(["normal", "normal"]))
    assert out["accuracy"] == 0.5 and out["recall"] == {"normal": 1.0, "oa_damper_stuck": 0.0}


def test_committed_validation_reference_metrics_are_consistent():
    """validation 結果裡的參考指標：說明寫清楚、和既有數字對得上（不需要真實資料）。"""
    metrics = json.loads(VALIDATION_METRICS.read_text(encoding="utf-8"))
    ref = metrics["reference_metrics"]
    assert "不用來選正式方法" in ref["note"]
    for key in ("answered_only", "uncalibrated_random_forest", "top2", "excluding_unobservable",
                "excluding_unobservable_label_free", "warm_normal_econ_forgiven"):
        assert ref[key]["definition"]
    # 有回答的時窗數＝主要指標的 coverage × 時窗數
    assert ref["answered_only"]["ai"]["windows"] == round(metrics["ai_with_abstention"]["coverage"] * metrics["windows"])
    # 校準前的 macro-F1 就是 model_manifest／三種模型比較裡的「未校準 validation macro-F1」
    assert ref["uncalibrated_random_forest"]["macro_f1"] == pytest.approx(0.4730, abs=5e-5)
    # REPORT 第 2 節：validation 的 21 個 Economizer 時窗都看不出來
    assert ref["excluding_unobservable"]["excluded_windows"] == 21
    assert ref["excluding_unobservable"]["economizer_windows_kept"] == 0



def test_warm_normal_econ_confusion_is_forgiven_only_in_warm_windows():
    """組長 10/7：時窗全保留，只在暖天時窗裡「正常」與「Economizer 設定異常」互相判錯不算錯，其他照算。"""
    y_true = np.array(["normal", "incorrect_economizer_setpoint", "normal", "oa_damper_stuck", "oa_damper_stuck"])
    y_pred = np.array(["incorrect_economizer_setpoint", "normal", "incorrect_economizer_setpoint", "normal",
                       "incorrect_economizer_setpoint"])
    warm = np.array([True, True, False, True, True])
    adjusted, forgiven = evaluate.forgive_normal_econ(y_true, y_pred, warm)
    assert forgiven.tolist() == [True, True, False, False, False]      # 冷天的、風門卡住的都照算
    assert adjusted.tolist() == ["normal", "incorrect_economizer_setpoint", "incorrect_economizer_setpoint",
                                 "normal", "incorrect_economizer_setpoint"]


def test_forgiven_version_keeps_all_windows():
    metrics = json.loads(VALIDATION_METRICS.read_text(encoding="utf-8"))
    block = metrics["reference_metrics"]["warm_normal_econ_forgiven"]
    assert block["ai"]["windows"] == block["baseline"]["windows"] == metrics["windows"]
    assert "校準後、不拒答" in metrics["reference_metrics"]["note"]
