"""資料品質檢查（docs/03 第 5 節的六種拒答情境）。"""

from datetime import datetime, timedelta, timezone

from app.modules.fault_analysis.quality import QUALITY_RULES, check_quality

TAIPEI = timezone(timedelta(hours=8))


def make_window(rows: int = 120, minutes_apart: int = 1) -> list[dict]:
    """預設跟訓練時窗一樣：每分鐘一筆、2 小時。"""
    start = datetime(2026, 9, 21, 9, 0, tzinfo=TAIPEI)
    window = []
    for i in range(rows):
        window.append({
            "timestamp": (start + timedelta(minutes=i * minutes_apart)).isoformat(),
            "outdoor_air_temp_c": 30.0 + 0.02 * i,
            "return_air_temp_c": 24.0 + 0.01 * (i % 5),
            "mixed_air_temp_c": 26.0 + 0.01 * i,
            "supply_air_temp_c": 14.0 + 0.02 * (i % 7),
            "oa_damper_command_pct": 20.0 + (i % 10),
            "fan_status": 1,
            "cooling_call": 1,
            "economizer_enabled": 0,
        })
    return window


def codes(report) -> set[str]:
    return {issue["code"] for issue in report.issues}


def test_clean_window_passes():
    report = check_quality(make_window())
    assert report.status == "pass", report.issues
    assert report.missing_ratio == 0


def test_empty_window_fails():
    assert "NO_OBSERVATIONS" in codes(check_quality([]))


def test_missing_field_fails():
    window = make_window()
    for row in window:
        del row["mixed_air_temp_c"]
    report = check_quality(window)
    assert report.status == "fail"
    assert "MISSING_FIELD" in codes(report)


def test_fahrenheit_temperature_fails():
    window = make_window()
    for row in window:
        row["outdoor_air_temp_c"] = row["outdoor_air_temp_c"] * 9 / 5 + 32
    assert "TEMPERATURE_OUT_OF_RANGE" in codes(check_quality(window))


def test_reversed_timestamps_fail():
    window = make_window()
    stamps = [row["timestamp"] for row in window][::-1]
    for row, stamp in zip(window, stamps):
        row["timestamp"] = stamp
    assert "TIMESTAMP_NOT_INCREASING" in codes(check_quality(window))


def test_timestamp_without_timezone_fails():
    window = make_window()
    window[0]["timestamp"] = "2026-09-21T09:00:00"
    assert "INVALID_TIMESTAMP" in codes(check_quality(window))


def test_extreme_spike_fails():
    window = make_window()
    window[30]["supply_air_temp_c"] = 55.0
    assert "EXTREME_OUTLIER" in codes(check_quality(window))


def test_short_window_fails():
    report = check_quality(make_window(QUALITY_RULES["min_rows"] - 1))
    assert "WINDOW_TOO_SHORT" in codes(report)


def test_all_constant_temperatures_fail():
    window = make_window()
    for row in window:
        for name in ("outdoor_air_temp_c", "return_air_temp_c", "mixed_air_temp_c", "supply_air_temp_c"):
            row[name] = 20.0
    assert "CONSTANT_SIGNAL" in codes(check_quality(window))


def test_non_numeric_value_fails():
    window = make_window()
    window[3]["supply_air_temp_c"] = "hot"
    assert "INVALID_VALUE_TYPE" in codes(check_quality(window))


def test_damper_percent_out_of_range_fails():
    window = make_window()
    window[5]["oa_damper_command_pct"] = 150
    assert "PERCENT_OUT_OF_RANGE" in codes(check_quality(window))


def test_hourly_sampling_is_out_of_distribution():
    window = make_window()
    start = datetime(2026, 9, 21, 0, 0, tzinfo=TAIPEI)
    for i, row in enumerate(window):
        row["timestamp"] = (start + timedelta(hours=i)).isoformat()
    report = check_quality(window)
    assert {"SAMPLING_INTERVAL_TOO_LONG", "WINDOW_SPAN_TOO_LONG"} <= codes(report)


def test_damper_given_as_fraction_fails():
    window = make_window()
    for row in window:
        row["oa_damper_command_pct"] = row["oa_damper_command_pct"] / 100
    assert "PERCENT_SCALE_SUSPECT" in codes(check_quality(window))


def test_closed_damper_is_not_mistaken_for_fraction():
    window = make_window()
    for row in window:
        row["oa_damper_command_pct"] = 0.0
    assert "PERCENT_SCALE_SUSPECT" not in codes(check_quality(window))


def test_every_4_minutes_is_rejected():
    """每 4 分鐘一筆、2 小時 30 筆：取樣比訓練時窗（每分鐘一筆）稀，筆數也不夠，要拒答。"""
    report = check_quality(make_window(rows=30, minutes_apart=4))
    assert report.status == "fail"
    assert {"SAMPLING_INTERVAL_TOO_LONG", "WINDOW_TOO_SHORT"} <= codes(report)


def test_window_one_minute_too_short_is_rejected():
    report = check_quality(make_window(rows=QUALITY_RULES["min_rows"] - 1))
    assert report.status == "fail"


def test_rules_match_the_training_window():
    """品質規則的筆數與時間跨度要跟訓練時窗的定義一致（pipeline/adapter.py：2 小時、至少 95% 的筆數）。"""
    import math

    import pytest

    adapter = pytest.importorskip("app.modules.fault_analysis.pipeline.adapter")
    assert QUALITY_RULES["min_rows"] == math.ceil(adapter.WINDOW_MINUTES * 0.95)
    assert QUALITY_RULES["max_window_span_min"] == adapter.WINDOW_MINUTES
