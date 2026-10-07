"""離線 pipeline 的單元測試：用自己造的小型 LBNL 格式 CSV，不需要真實資料。"""

import sys

import numpy as np
import pytest

pd = pytest.importorskip("pandas")

from app.modules.fault_analysis.pipeline import adapter, compare_models, svg  # noqa: E402
from app.modules.fault_analysis.pipeline.build_manifest import describe  # noqa: E402
from app.modules.fault_analysis.pipeline.train import abstain_mask, choose_thresholds  # noqa: E402


def write_lbnl_csv(path, minutes: int = 300, fan_on_from: int = 60) -> None:
    """模仿 ORNL_RTU CSV：華氏溫度、關機時回風／送風是字串 NAN。"""
    times = pd.date_range("2021-04-06 06:00", periods=minutes, freq="min")
    rows = []
    for i, t in enumerate(times):
        on = i >= fan_on_from
        rows.append({
            "Datetime": t.strftime("%Y-%m-%d %H:%M:%S"),
            "RTU_OA_TEMP": 50.0,
            "RTU_RA_TEMP": 72.0 if on else "NAN",
            "RTU_MA_TEMP": 68.0,
            "RTU_SA_TEMP": 55.0 if on else "NAN",
            "RTU_OA_DMPR_DM": 50.0,
            "RTU_SA_FAN_WATT": 1800.0 if on else 19.0,
            "RTU_COMP_WATT_1": 3000.0 if i % 2 else 2.8,
            "RTU_COMP_WATT_2": 2.8,
        })
    pd.DataFrame(rows).to_csv(path, index=False)


def test_adapter_converts_units_and_derives_status(tmp_path):
    path = tmp_path / "case.csv"
    write_lbnl_csv(path)
    frame = adapter.load_case_file(path)
    on = frame.iloc[100]
    assert on["outdoor_air_temp_c"] == pytest.approx(10.0)          # 50°F
    assert on["return_air_temp_c"] == pytest.approx(22.222, abs=1e-3)
    assert on["fan_status"] == 1
    off = frame.iloc[0]
    assert off["fan_status"] == 0 and np.isnan(off["return_air_temp_c"])
    assert str(frame["timestamp"].dt.tz) == adapter.SOURCE_TIMEZONE
    observation = adapter.to_observations(frame.iloc[[100]])[0]
    assert observation["timestamp"].endswith("-04:00")               # 4 月是美東夏令時間
    assert "economizer_enabled" not in observation                   # 沒有來源就不補值


def test_windows_only_while_fan_is_running(tmp_path):
    path = tmp_path / "case.csv"
    write_lbnl_csv(path, minutes=420, fan_on_from=60)                # 06:00 開始，07:00 開機
    frame = adapter.load_case_file(path)
    windows = list(adapter.iter_windows(frame, stride_minutes=120))
    assert windows, "應該至少有一個運轉中的時窗"
    for start, piece in windows:
        assert len(piece) == adapter.WINDOW_MINUTES
        assert (piece["fan_status"] == 1).all()
        assert start.hour >= 7
    ids = [adapter.window_id("ORNL_RTU/OA_damper_stuck_050_Spring_2021.csv", start) for start, _ in windows]
    assert ids[0].startswith("OA_damper_stuck_050_Spring_2021_2021040")
    assert len(set(ids)) == len(ids)


def test_manifest_rows_rejects_unknown_split():
    with pytest.raises(ValueError):
        adapter.manifest_rows({"holdout"})


@pytest.mark.parametrize("stem,original,intensity", [
    ("ERTU_Fall_2020", "ERTU", "none (unfaulted baseline)"),
    ("OA_damper_stuck_005_Spring_2021", "OA_damper_stuck", "damper stuck at 5%"),
    ("Inc_Eco_SP_-4_Winter_2022", "Inc_Eco_SP", "economizer setpoint offset -4 degC (LBNL file name; data show the actual setpoint moved the opposite way)"),
    ("SA_temp_bias_2_Summer_2021", "SA_temp_bias", "supply air temperature sensor bias 2 degC"),
])
def test_describe_case_file_names(stem, original, intensity):
    info = describe(stem)
    assert info["original_label"] == original
    assert info["fault_intensity"] == intensity


def test_describe_rejects_unknown_file_name():
    with pytest.raises(ValueError):
        describe("RTU_sim_baseline")


def test_choose_thresholds_prefers_coverage_when_accuracy_is_met():
    classes = np.array(["a", "b"])
    proba = np.array([[0.95, 0.05], [0.9, 0.1], [0.55, 0.45], [0.52, 0.48]])
    y_true = np.array(["a", "a", "b", "b"])                           # 後兩個低信心的都判錯
    found = choose_thresholds(proba, y_true, classes)
    kept = ~abstain_mask(proba, found["confidence"], found["margin"])
    assert kept.tolist() == [True, True, False, False]
    assert found["selective_accuracy"] == 1.0


def test_svg_chart_escapes_text():
    chart = svg.line_chart("<標題>", "x", "y", {"a&b": [(0, 0), (1, 1)]}, diagonal=True)
    assert chart.startswith("<svg") and chart.endswith("</svg>")
    assert "&lt;標題&gt;" in chart and "a&amp;b" in chart


def test_evaluate_refuses_locked_test_without_confirmation(monkeypatch):
    from app.modules.fault_analysis.pipeline import evaluate

    monkeypatch.setattr(sys, "argv", ["evaluate", "--split", "test"])
    with pytest.raises(SystemExit) as exit_info:
        evaluate.main()
    assert exit_info.value.code == 2


# --- compare_models（三種模型比較，_m3_notes/09_三種模型比較的事先規則.md 規則 2） ---
# 這裡只測 choose_family 這個純函式，以及「compare_models 完全沒有辦法讀到 test」；
# 不需要真的訓練 LightGBM／XGBoost，所以不用 importorskip。


def test_choose_family_keeps_baseline_when_gain_is_below_threshold():
    """沒有模型贏過門檻（0.03）：維持 Random Forest。"""
    result = compare_models.choose_family({"random_forest": 0.50, "lightgbm": 0.52, "xgboost": 0.51})
    assert result == "random_forest"


def test_choose_family_switches_at_min_gain():
    """剛好贏 0.03：換成那個模型（「以上」含等於）。"""
    result = compare_models.choose_family({"random_forest": 0.50, "lightgbm": 0.53, "xgboost": 0.48})
    assert result == "lightgbm"


def test_choose_family_picks_highest_when_several_pass():
    """兩個都贏超過門檻時，選分數較高的那個。"""
    result = compare_models.choose_family({"random_forest": 0.50, "lightgbm": 0.54, "xgboost": 0.60})
    assert result == "xgboost"


def test_compare_models_has_no_way_to_read_test_split():
    """compare_models 不能有 --split 這種參數，資料只能來自 train／validation（事先規則：完全不讀 test）。"""
    import inspect
    import re

    assert inspect.signature(compare_models.main).parameters == {}
    source = inspect.getsource(compare_models)
    assert "argparse" not in source
    splits_used = set(re.findall(r'build_feature_table\("([^"]+)"', source))
    assert splits_used, "應該至少呼叫 build_feature_table 讀取資料"
    assert splits_used <= {"train", "validation"}
