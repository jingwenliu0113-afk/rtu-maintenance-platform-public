"""
Building 59 轉檔（組長 M3 計畫第 5 項）：只用很小的假資料，檔名、欄名、日期格式跟真實檔案一樣。
判斷走真的 service.analyze，門檻不動；這裡驗轉檔有沒有把資料照實交過去，不驗判得準不準（Building 59 沒有標準答案）。
"""

from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from app.modules.fault_analysis import service
from app.modules.fault_analysis.pipeline import building59
from app.modules.fault_analysis.telemetry import ALL_COLUMNS, parse_csv

RTU = "rtu_001"
SUMMER = datetime(2019, 7, 1, 20, 0)   # 檔案時鐘（UTC），當地 13:00
ISO = "iso"
SLASH = "slash"
STREAMS = {   # 參數名 → (檔名, 欄名字尾, 日期寫法)，跟真實檔案一樣每檔不同
    "sa": ("rtu_sa_t.csv", "sa_temp", ISO),
    "ra": ("rtu_ra_t.csv", "ra_temp", SLASH),
    "ma": ("rtu_ma_t.csv", "ma_temp", SLASH),
    "oa": ("rtu_oa_t.csv", "oa_temp", SLASH),
    "damper": ("rtu_oa_damper.csv", "oadmpr_pct", SLASH),
    "fan": ("rtu_fan_spd.csv", "sf_vfd_spd_fbk_tn", ISO),
}


def stamp_text(moment: datetime, style: str) -> str:
    if style == ISO:
        return moment.strftime("%Y-%m-%d %H:%M:%S")
    return f"{moment.year}/{moment.month}/{moment.day} {moment.hour}:{moment.minute:02d}"


def write_stream(directory: Path, name: str, moments: list[datetime], values: list[float | None]) -> None:
    filename, suffix, style = STREAMS[name]
    lines = [f"date,{RTU}_{suffix}"]
    lines += [f"{stamp_text(m, style)},{'' if v is None else v}" for m, v in zip(moments, values)]
    (directory / filename).write_text("\n".join(lines) + "\n", encoding="utf-8")


def append_line(directory: Path, name: str, line: str) -> None:
    with (directory / STREAMS[name][0]).open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def as_list(value, count: int) -> list:
    return list(value) if isinstance(value, (list, tuple)) else [value] * count


def write_source(directory: Path, count: int = 120, step: int = 1, start: datetime = SUMMER, **values) -> None:
    """預設是一段風機運轉、溫度略有變化、風門在動的資料；要改哪一欄就傳哪一欄。"""
    defaults = {
        "sa": [58 + i * 0.02 for i in range(count)],
        "ra": [72 + i * 0.01 for i in range(count)],
        "ma": [65 + i * 0.01 for i in range(count)],
        "oa": [60 + i * 0.02 for i in range(count)],
        "damper": [30 + i % 5 for i in range(count)],
        "fan": 80.0,
    }
    moments = [start + timedelta(minutes=i * step) for i in range(count)]
    for name in STREAMS:
        write_stream(directory, name, moments, as_list(values.get(name, defaults[name]), count))


def load(directory: Path) -> pd.DataFrame:
    return building59.load_rtu(directory, RTU)


def only_segment(frame: pd.DataFrame) -> tuple[pd.Timestamp, list[dict]]:
    segments = list(building59.iter_segments(frame))
    assert len(segments) == 1
    return segments[0]


def analyze(frame: pd.DataFrame) -> dict:
    _, observations = only_segment(frame)
    return service.analyze("offline", building59.DATASET_ID, "w", observations, [])


def fail_codes(record: dict) -> set[str]:
    return {i["code"] for i in record["data_quality"]["issues"] if i["severity"] == "fail"}


def test_output_is_the_fixed_format_and_passes_the_real_import_parser(tmp_path):
    write_source(tmp_path)
    frame = load(tmp_path)
    assert tuple(frame.columns) == ALL_COLUMNS
    target = tmp_path / "out.csv"
    building59.write_fixed_format(frame, target)
    readings = parse_csv(target.read_bytes())
    assert len(readings) == 120
    assert all(r["cooling_call"] is None and r["economizer_enabled"] is None for r in readings)


def test_fahrenheit_becomes_celsius(tmp_path):
    write_source(tmp_path, sa=[50.0 + i % 2 for i in range(120)])
    assert load(tmp_path)["supply_air_temp_c"].iloc[0] == pytest.approx(10.0)


def test_each_file_uses_its_own_date_format_and_rows_line_up(tmp_path):
    write_source(tmp_path)
    frame = load(tmp_path)
    assert len(frame) == 120                                     # 兩種寫法對齊成同一分鐘，不是 240 列
    assert frame[["outdoor_air_temp_c", "supply_air_temp_c"]].notna().all().all()


def test_a_date_written_the_way_the_description_claims_is_rejected(tmp_path):
    """說明文件寫 %m/%d/%Y，實際是 %Y/%m/%d。格式不對要停下來，不能靠猜。"""
    write_source(tmp_path)
    (tmp_path / "rtu_oa_t.csv").write_text(f"date,{RTU}_oa_temp\n7/1/2019 20:00,60.0\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load(tmp_path)


def test_file_clock_is_utc_and_output_carries_the_site_offset(tmp_path):
    write_source(tmp_path)
    assert load(tmp_path)["timestamp"].iloc[0].isoformat() == "2019-07-01T13:00:00-07:00"


def test_winter_gets_the_standard_offset(tmp_path):
    write_source(tmp_path, start=datetime(2019, 1, 15, 20, 0))
    assert load(tmp_path)["timestamp"].iloc[0].isoformat() == "2019-01-15T12:00:00-08:00"


@pytest.mark.parametrize("change_at", [datetime(2019, 3, 10, 10, 0), datetime(2019, 11, 3, 8, 0)])
def test_no_minute_is_lost_or_repeated_across_daylight_saving_changes(tmp_path, change_at):
    write_source(tmp_path, start=change_at)
    frame = load(tmp_path)
    assert len(frame) == 120
    assert "TIMESTAMP_NOT_INCREASING" not in fail_codes(analyze(frame))


@pytest.mark.parametrize(("speed", "expected"), [(80.0, 1.0), (15.0, 1.0), (1.5, 0.0)])
def test_fan_status_comes_from_supply_fan_speed(tmp_path, speed, expected):
    write_source(tmp_path, fan=speed)
    assert (load(tmp_path)["fan_status"] == expected).all()


@pytest.mark.parametrize("speed", [-25.0, -24.9, 0.0])
def test_impossible_fan_speed_is_missing_not_stopped(tmp_path, speed):
    """-25 是不可能的轉速；真的停機讀值是 1–5%，剛好 0 是整理時補的。"""
    write_source(tmp_path, fan=speed)
    assert load(tmp_path)["fan_status"].isna().all()


@pytest.mark.parametrize(("name", "column"), [("sa", "supply_air_temp_c"), ("ra", "return_air_temp_c"),
                                              ("ma", "mixed_air_temp_c"), ("oa", "outdoor_air_temp_c")])
def test_zero_fahrenheit_is_a_filled_value_not_a_reading(tmp_path, name, column):
    write_source(tmp_path, **{name: [0.0] + [60.0 + i * 0.01 for i in range(119)]})
    frame = load(tmp_path)
    assert pd.isna(frame[column].iloc[0])
    assert frame[column].iloc[1:].notna().all()


def test_damper_zero_while_fan_runs_is_missing(tmp_path):
    write_source(tmp_path, damper=0.0, fan=80.0)
    assert load(tmp_path)["oa_damper_command_pct"].isna().all()


def test_damper_zero_with_the_fan_really_off_stays_zero(tmp_path):
    write_source(tmp_path, damper=0.0, fan=1.5)
    assert (load(tmp_path)["oa_damper_command_pct"] == 0.0).all()


def test_damper_zero_when_fan_is_unknown_is_missing(tmp_path):
    write_source(tmp_path, damper=0.0, fan=-25.0)
    assert load(tmp_path)["oa_damper_command_pct"].isna().all()


def test_real_damper_values_are_untouched(tmp_path):
    write_source(tmp_path, damper=[5.0, 10.0, 28.0, 100.0] * 30)
    assert load(tmp_path)["oa_damper_command_pct"].head(4).tolist() == [5.0, 10.0, 28.0, 100.0]


def test_same_minute_with_different_values_is_missing_not_picked(tmp_path):
    write_source(tmp_path)
    append_line(tmp_path, "sa", "2019-07-01 20:05:00,99.0")
    frame = load(tmp_path)
    assert len(frame) == 120
    assert pd.isna(frame["supply_air_temp_c"].iloc[5])


def test_same_minute_with_the_same_value_keeps_it(tmp_path):
    write_source(tmp_path, sa=[60.0 + (i % 2) for i in range(120)])
    append_line(tmp_path, "sa", "2019-07-01 20:05:00,61.0")
    assert load(tmp_path)["supply_air_temp_c"].iloc[5] == pytest.approx((61.0 - 32) * 5 / 9)


def test_filled_zero_does_not_cancel_the_real_reading_in_the_same_minute(tmp_path):
    write_source(tmp_path, sa=[60.0 + (i % 2) for i in range(120)])
    append_line(tmp_path, "sa", "2019-07-01 20:05:00,0.0")
    assert load(tmp_path)["supply_air_temp_c"].iloc[5] == pytest.approx((61.0 - 32) * 5 / 9)


def test_a_row_with_seconds_joins_its_minute(tmp_path):
    write_source(tmp_path)
    append_line(tmp_path, "fan", "2019-07-01 20:05:43,80.0")
    frame = load(tmp_path)
    assert len(frame) == 120
    assert frame["timestamp"].dt.second.eq(0).all()


def test_nothing_is_interpolated_between_five_minute_rows(tmp_path):
    write_source(tmp_path, count=24, step=5)
    assert len(load(tmp_path)) == 24


def test_minute_present_in_only_one_file_keeps_the_others_empty(tmp_path):
    write_source(tmp_path)
    append_line(tmp_path, "sa", "2019-07-01 22:00:00,60.0")
    last = load(tmp_path).iloc[-1]
    assert last["supply_air_temp_c"] == pytest.approx((60.0 - 32) * 5 / 9)
    assert pd.isna(last["outdoor_air_temp_c"])


def test_segments_are_two_hours_without_overlap_on_the_utc_grid(tmp_path):
    write_source(tmp_path, count=241)   # 20:00 UTC 起 4 小時又 1 分鐘：多出來的那段不完整，不算一段
    segments = list(building59.iter_segments(load(tmp_path)))
    assert [start.isoformat() for start, _ in segments] == ["2019-07-01T20:00:00+00:00", "2019-07-01T22:00:00+00:00"]
    assert [len(rows) for _, rows in segments] == [120, 120]


def test_a_gap_is_still_a_segment_with_no_observations(tmp_path):
    write_source(tmp_path)
    append_line(tmp_path, "sa", "2019-07-02 00:00:00,60.0")
    append_line(tmp_path, "sa", "2019-07-02 01:59:00,60.0")
    segments = list(building59.iter_segments(load(tmp_path)))
    assert [len(rows) for _, rows in segments] == [120, 0, 2]


def test_full_minute_data_reaches_the_degraded_judgement(tmp_path):
    write_source(tmp_path)
    record = analyze(load(tmp_path))
    assert (record["label"], record["method"]) == ("unknown", "rule_based_degraded")
    assert record["baseline"]["rules_not_checked"] == ["R2"]


def test_constant_damper_above_minimum_position_hits_r1(tmp_path):
    write_source(tmp_path, damper=28.0)
    record = analyze(load(tmp_path))
    assert (record["label"], record["method"], record["baseline"]["rule"]) == (
        "oa_damper_stuck", "rule_based_degraded", "R1")


def test_damper_held_at_ten_percent_with_cold_outdoor_air_hits_r3(tmp_path):
    write_source(tmp_path, damper=10.0, oa=[45 + i * 0.01 for i in range(120)], ma=[69 + i * 0.01 for i in range(120)])
    record = analyze(load(tmp_path))
    assert (record["label"], record["baseline"]["rule"]) == ("incorrect_economizer_setpoint", "R3")


def test_r3_hit_when_outdoor_air_is_too_warm_to_tell_is_a_separate_reason(tmp_path):
    """外氣都高於切換點時 service 會拒答；原因不能算成「R1、R3 都沒中」。"""
    write_source(tmp_path, damper=10.0, ma=[70 + i * 0.01 for i in range(120)])
    record = analyze(load(tmp_path))
    assert (record["label"], record["baseline"]["rule"]) == ("unknown", "R3")
    assert building59.segment_row(RTU, SUMMER, record)["reason"] == building59.REASON_R3_UNOBSERVABLE


def test_five_minute_data_is_stopped_by_quality_as_is(tmp_path):
    write_source(tmp_path, count=24, step=5)
    record = analyze(load(tmp_path))
    assert (record["label"], record["method"]) == ("unknown", "none")
    assert {"SAMPLING_INTERVAL_TOO_LONG", "WINDOW_TOO_SHORT"} <= fail_codes(record)


def test_fan_off_is_not_judged(tmp_path):
    write_source(tmp_path, fan=1.5)
    record = analyze(load(tmp_path))
    assert (record["label"], record["method"]) == ("unknown", "none")
    assert building59.segment_row(RTU, SUMMER, record)["reason"] == building59.REASON_FAN


def test_segment_row_names_the_reason(tmp_path):
    write_source(tmp_path)
    assert building59.segment_row(RTU, SUMMER, analyze(load(tmp_path)))["reason"] == building59.REASON_NO_RULE_HIT
    write_source(tmp_path, count=24, step=5)
    row = building59.segment_row(RTU, SUMMER, analyze(load(tmp_path)))
    assert row["reason"] == "SAMPLING_INTERVAL_TOO_LONG+WINDOW_TOO_SHORT"


def test_empty_segment_reason_is_no_observations():
    record = service.analyze("offline", building59.DATASET_ID, "w", [], [])
    assert building59.segment_row(RTU, SUMMER, record)["reason"] == "NO_OBSERVATIONS"


def test_a_judged_segment_has_no_reason(tmp_path):
    write_source(tmp_path, damper=28.0)
    row = building59.segment_row(RTU, SUMMER, analyze(load(tmp_path)))
    assert row["reason"] is None
    assert (row["rule"], row["damper_mean_pct"]) == ("R1", 28.0)


def test_summary_counts_labels_methods_and_reasons_by_rtu():
    rows = [
        {"rtu": "rtu_001", "start": "t", "label": "unknown", "method": "none", "reason": "NO_OBSERVATIONS",
         "rule": None, "damper_mean_pct": None},
        {"rtu": "rtu_001", "start": "t", "label": "oa_damper_stuck", "method": "rule_based_degraded", "reason": None,
         "rule": "R1", "damper_mean_pct": 28.0},
        {"rtu": "rtu_002", "start": "t", "label": "unknown", "method": "rule_based_degraded",
         "reason": building59.REASON_NO_RULE_HIT, "rule": "none", "damper_mean_pct": 40.0},
    ]
    summary = building59.summarize(rows)
    assert summary["all"]["segments"] == 3
    assert summary["all"]["unknown"] == 2
    assert summary["all"]["label"] == {"unknown": 2, "oa_damper_stuck": 1}
    assert summary["all"]["method"] == {"none": 1, "rule_based_degraded": 2}
    assert summary["all"]["r1_damper_mean_pct"] == {"28.0": 1}
    assert summary["rtu_001"]["unknown_reason"] == {"NO_OBSERVATIONS": 1}
    assert summary["rtu_002"]["segments"] == 1


def test_cleaning_report_counts_what_was_treated_as_missing(tmp_path):
    write_source(tmp_path, fan=[-25.0] + [80.0] * 119, damper=[0.0, 0.0] + [30.0] * 118)
    frame, report = building59.load_rtu_with_report(tmp_path, RTU)
    assert len(frame) == 120
    assert report["fan_impossible"] == 1
    assert report["damper_zero_missing"] == 2
    assert report["damper_zero_kept"] == 0
