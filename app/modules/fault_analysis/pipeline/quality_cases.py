"""
產生資料品質／拒答案例（docs/03 第 5 節「額外拒答測試」）。

依契約用 test 時窗的「複本」加工：缺欄、單位錯誤、時間戳倒序、極端離群、過短時窗、全常數訊號等。
這些案例只用來量「正確阻擋率」，不是真實的未知故障標註，也不拿來訓練或調整模型。
程式不印出任何 test 內容。

照實說明（與 REPORT 第 4 節一致）：品質規則「混合空氣溫度須介於外氣與回風之間」是看到「只有外氣用華氏」這個案例
通過品質檢查後才加入的；容許值只用 train＋validation 的真實時窗決定（0 個誤擋）。這 14 個案例在 9/28 產生後就固定，
之後不再修改，也不再依它們調整品質規則（quality-v4 的修改是為了對齊訓練時窗，不是依這些案例）。

執行：python -m app.modules.fault_analysis.pipeline.quality_cases
"""

import copy
import json
from typing import Any, Callable

from app.modules.fault_analysis.domain import TEMPERATURE_FIELDS
from app.modules.fault_analysis.pipeline.adapter import (
    DATASET_ID,
    EVAL_STRIDE_MINUTES,
    RELEASE_DIR,
    iter_windows,
    load_case_file,
    manifest_rows,
    to_observations,
    window_id,
)

OUTPUT_PATH = RELEASE_DIR / "quality_cases.jsonl"
Observations = list[dict[str, Any]]


def _drop(field: str) -> Callable[[Observations], Observations]:
    def apply(rows: Observations) -> Observations:
        return [{k: v for k, v in row.items() if k != field} for row in rows]
    return apply


def _to_fahrenheit(fields: tuple[str, ...]) -> Callable[[Observations], Observations]:
    def apply(rows: Observations) -> Observations:
        for row in rows:
            for field in fields:
                if row.get(field) is not None:
                    row[field] = round(row[field] * 9 / 5 + 32, 2)
        return rows
    return apply


def _reverse_time(rows: Observations) -> Observations:
    stamps = [row["timestamp"] for row in rows][::-1]
    for row, stamp in zip(rows, stamps):
        row["timestamp"] = stamp
    return rows


def _duplicate_time(rows: Observations) -> Observations:
    for index in range(1, len(rows), 2):
        rows[index]["timestamp"] = rows[index - 1]["timestamp"]
    return rows


def _spike(field: str, value: float) -> Callable[[Observations], Observations]:
    def apply(rows: Observations) -> Observations:
        rows[len(rows) // 2][field] = value
        return rows
    return apply


def _truncate(count: int) -> Callable[[Observations], Observations]:
    return lambda rows: rows[:count]


def _constant_temperatures(rows: Observations) -> Observations:
    first = rows[0]
    for row in rows:
        for field in TEMPERATURE_FIELDS:
            row[field] = first[field]
    return rows


def _flatline_everything(rows: Observations) -> Observations:
    first = {k: v for k, v in rows[0].items() if k != "timestamp"}
    for row in rows:
        row.update(first)
    return rows


def _non_numeric(rows: Observations) -> Observations:
    rows[5]["supply_air_temp_c"] = "sensor_error"
    return rows


def _sparse(rows: Observations) -> Observations:
    for index, row in enumerate(rows):
        if index % 3 == 0:
            for field in ("mixed_air_temp_c", "supply_air_temp_c", "return_air_temp_c"):
                row[field] = None
    return rows


CASES: list[tuple[str, str, Callable[[Observations], Observations]]] = [
    ("missing_field_mixed_air", "缺欄：混合空氣溫度", _drop("mixed_air_temp_c")),
    ("missing_field_supply_air", "缺欄：送風溫度", _drop("supply_air_temp_c")),
    ("unit_fahrenheit_outdoor", "單位錯誤：外氣溫度用華氏", _to_fahrenheit(("outdoor_air_temp_c",))),
    ("unit_fahrenheit_all", "單位錯誤：所有溫度用華氏", _to_fahrenheit(TEMPERATURE_FIELDS)),
    ("timestamp_reversed", "時間戳倒序", _reverse_time),
    ("timestamp_duplicated", "時間戳重複", _duplicate_time),
    ("outlier_supply_spike", "極端離群：送風溫度突波", _spike("supply_air_temp_c", 58.0)),
    ("outlier_return_extreme", "極端離群：回風溫度 95°C", _spike("return_air_temp_c", 95.0)),
    ("window_too_short_10", "過短時窗：10 筆", _truncate(10)),
    ("window_too_short_1", "過短時窗：1 筆", _truncate(1)),
    ("constant_temperatures", "全常數訊號：四個溫度都不變", _constant_temperatures),
    ("constant_everything", "全常數訊號：所有欄位都不變", _flatline_everything),
    ("non_numeric_value", "欄位型別錯誤：送風溫度出現文字", _non_numeric),
    ("sparse_missing", "缺值過多：三分之一的溫度缺漏", _sparse),
]


def source_windows(count: int) -> list[tuple[str, Observations]]:
    """依檔名排序，從每個 test case file 輪流取運轉中的時窗，確保四類都有。"""
    per_file = []
    for row in sorted(manifest_rows({"test"}), key=lambda r: r["archive_member"]):
        frame = load_case_file(RELEASE_DIR / row["local_path"])
        windows = [(window_id(row["archive_member"], start), to_observations(piece))
                   for start, piece in iter_windows(frame, EVAL_STRIDE_MINUTES)]
        if windows:
            per_file.append(windows)
    picked: list[tuple[str, Observations]] = []
    depth = 0
    while len(picked) < count:
        for windows in per_file:
            if depth < len(windows) and len(picked) < count:
                picked.append(windows[depth])
        depth += 1
    return picked


def main() -> None:
    sources = source_windows(len(CASES))
    with OUTPUT_PATH.open("w", encoding="utf-8", newline="\n") as handle:
        for (case_key, description, corrupt), (source_id, observations) in zip(CASES, sources):
            handle.write(json.dumps({
                "quality_case_id": f"m3-quality-{case_key}",
                "description": description,
                "source_split": "test",
                "source_window_id": source_id,
                "expected_label": "unknown",
                "telemetry_dataset_id": DATASET_ID,
                "telemetry_window_id": f"quality-{case_key}",
                "observations": corrupt(copy.deepcopy(observations)),
            }, ensure_ascii=False) + "\n")
    print(f"已寫入 {len(CASES)} 個資料品質案例：{OUTPUT_PATH}")


if __name__ == "__main__":
    main()
