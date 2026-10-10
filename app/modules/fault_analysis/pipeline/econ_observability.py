"""
Economizer 設定異常的「可觀測時窗」計算（REPORT 第 2 節；2026-10-06 更正）。

只讀 train＋validation（manifest_rows 明確指定），絕不讀 test。不訓練模型、不改清冊與標籤。

依據（LBNL FDD Data Sets RTU 說明文件，Experimental RTU 一節）：
  - E1.2 Economizer：外氣溫度低於設定值（預設 50°F＝10°C）且混合空氣高於 45°F 時啟用；OA 風門最小開度永遠 10%；
    使用模式 7:00–22:00
  - Table E2／E3：Economizer 故障是修改控制程式裡的設定值，強度單位 °C（Inc_Eco_SP_±2／±4）
資料推論（不是文件寫的）：檔名正負號與設定值實際改變的方向相反，故障設定值 = 10°C − 檔名數字。
  證據由本程式一併輸出（econ_damper_open_by_oat.csv：各組外氣溫度 1°C 區間的風門打開比例）。

可觀測時窗的判斷條件（本報告的分析條件；不代表其他時窗用別的訊號一定無法辨識）：
  - 時窗：每個 Economizer 檔切成不重疊的 2 小時運轉時窗，通過品質檢查且算得出特徵（與評估相同，共 84 個）
  - 一分鐘「在可觀測區間」：風機運轉、OCCU_MOD = 1、混合空氣 > 45°F、外氣嚴格介於 10°C 與故障設定值之間
  - 這樣的分鐘至少 15 分鐘 → 可觀測

執行：python -m app.modules.fault_analysis.pipeline.econ_observability
輸出：reports/validation/econ_observability.csv、reports/validation/econ_damper_open_by_oat.csv
"""

import re
from pathlib import Path

import numpy as np
import pandas as pd

from app.modules.fault_analysis.features import NotEnoughOperation, compute_features
from app.modules.fault_analysis.pipeline.adapter import (
    EVAL_STRIDE_MINUTES,
    RELEASE_DIR,
    SOURCE_TIMEZONE,
    iter_windows,
    load_case_file,
    manifest_rows,
    to_observations,
    window_id,
)
from app.modules.fault_analysis.quality import check_quality

SPLITS = {"train", "validation"}              # 不含 test
CORRECT_SETPOINT_C = 10.0                      # 文件 E1.2：50°F
MA_ENABLE_C = (45.0 - 32.0) * 5.0 / 9.0        # 文件 E1.2：混合空氣 > 45°F
MIN_POSITION_PCT = 10.0                        # 文件 E1.2：最小開度永遠 10%
OPEN_ABOVE_MIN_PCT = 5.0                       # 「風門打開」＝命令 ≥ 最小開度＋5 個百分點（證據表用）
MIN_MINUTES = 15
SENSITIVITY_MINUTES = (5, 15, 30)
REPORT_DIR = Path(__file__).resolve().parents[1] / "reports" / "validation"
ECON = "incorrect_economizer_setpoint"


def file_number(name: str) -> float:
    """Inc_Eco_SP_-4_Fall_2020 → -4.0"""
    match = re.search(r"Inc_Eco_SP_(-?\d+)_", name)
    if not match:
        raise ValueError(f"不是 Economizer 故障檔：{name}")
    return float(match.group(1))


def fault_setpoint_c(number: float) -> float:
    """資料推論：檔名數字為 −4 的檔，設定值實際約 14°C（風門開到約 14°C）；+4 約 6°C。"""
    return CORRECT_SETPOINT_C - number


def observable_band(number: float) -> tuple[float, float]:
    """正確與故障設定值之間：只有外氣落在這裡時，正常與故障的風門動作才會不同。"""
    return tuple(sorted((CORRECT_SETPOINT_C, fault_setpoint_c(number))))


def load_with_occupancy(path: Path) -> pd.DataFrame:
    frame = load_case_file(path)
    raw = pd.read_csv(path, na_values=["NAN", "NaN", ""], usecols=["Datetime", "OCCU_MOD"])
    raw["timestamp"] = pd.to_datetime(raw["Datetime"]).dt.tz_localize(
        SOURCE_TIMEZONE, ambiguous="NaT", nonexistent="NaT")
    return frame.merge(raw[["timestamp", "OCCU_MOD"]].dropna(subset=["timestamp"]), on="timestamp", how="left")


def enabled_minutes(piece: pd.DataFrame) -> pd.Series:
    return ((piece["fan_status"] == 1) & (piece["OCCU_MOD"] == 1) & (piece["mixed_air_temp_c"] > MA_ENABLE_C))


def minutes_in_band(piece: pd.DataFrame, number: float, require_cooling: bool = False) -> int:
    """一個時窗裡，啟用條件成立且外氣落在可觀測區間內的分鐘數（REPORT 第 2 節的定義；evaluate 的參考指標也用這個）。"""
    low, high = observable_band(number)
    oat = piece["outdoor_air_temp_c"]
    in_band = enabled_minutes(piece) & (oat > low) & (oat < high)
    if require_cooling:
        in_band &= piece["cooling_call"] == 1
    return int(in_band.sum())


def window_rows(row: dict, frame: pd.DataFrame) -> list[dict]:
    name = Path(row["archive_member"]).stem
    number = file_number(name)
    low, high = observable_band(number)
    out = []
    for start, piece in iter_windows(frame, EVAL_STRIDE_MINUTES):
        report = check_quality(to_observations(piece.drop(columns=["OCCU_MOD"])))
        if not report.passed:
            continue
        try:
            compute_features(report.series)
        except NotEnoughOperation:
            continue
        minutes = minutes_in_band(piece, number)
        out.append({
            "window_id": window_id(row["archive_member"], start), "split": row["split"], "file": name,
            "file_number": number, "fault_setpoint_c": fault_setpoint_c(number),
            "band_low_c": round(low, 2), "band_high_c": round(high, 2),
            "minutes_in_band": minutes, "minutes_in_band_with_cooling": minutes_in_band(piece, number, require_cooling=True),
            "observable": bool(minutes >= MIN_MINUTES),
        })
    return out


def damper_open_by_oat(rows: list[dict], frames: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """資料推論的證據：啟用條件成立的分鐘，各組在外氣 1°C 區間的風門打開比例。"""
    parts = []
    for row in rows:
        name = Path(row["archive_member"]).stem
        if row["label"] == "normal":
            group = "normal"
        elif row["label"] == ECON:
            group = f"Inc_Eco_SP_{int(file_number(name))}"
        else:
            continue
        frame = frames[name]
        minutes = frame[enabled_minutes(frame) & frame["outdoor_air_temp_c"].notna() & frame["oa_damper_command_pct"].notna()]
        parts.append(pd.DataFrame({
            "group": group, "oat_bin_c": np.floor(minutes["outdoor_air_temp_c"]).astype(int),
            "open": minutes["oa_damper_command_pct"] >= MIN_POSITION_PCT + OPEN_ABOVE_MIN_PCT}))
    data = pd.concat(parts)
    table = data.groupby(["group", "oat_bin_c"])["open"].agg(open_ratio="mean", minutes="count").reset_index()
    table["open_ratio"] = table["open_ratio"].round(3)
    return table[(table["oat_bin_c"] >= 0) & (table["oat_bin_c"] <= 25)]


def main() -> None:
    rows = manifest_rows(SPLITS)
    assert {row["split"] for row in rows} <= SPLITS
    frames = {Path(row["archive_member"]).stem: load_with_occupancy(RELEASE_DIR / row["local_path"])
              for row in rows if row["label"] in ("normal", ECON)}
    windows = [w for row in rows if row["label"] == ECON
               for w in window_rows(row, frames[Path(row["archive_member"]).stem])]
    table = pd.DataFrame(windows)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    table.to_csv(REPORT_DIR / "econ_observability.csv", index=False, lineterminator="\n")
    damper_open_by_oat(rows, frames).to_csv(REPORT_DIR / "econ_damper_open_by_oat.csv", index=False, lineterminator="\n")

    print(f"Economizer 時窗 {len(table)} 個（train＋validation）")
    for minutes in SENSITIVITY_MINUTES:
        hit = table["minutes_in_band"] >= minutes
        val = table["split"] == "validation"
        print(f"  ≥ {minutes:2d} 分鐘：{int(hit.sum())}／{len(table)}（validation {int((hit & val).sum())}／{int(val.sum())}）")
    cool = table["minutes_in_band_with_cooling"] >= MIN_MINUTES
    print(f"  ≥ {MIN_MINUTES} 分鐘且壓縮機運轉：{int(cool.sum())}／{len(table)}")


if __name__ == "__main__":
    main()
