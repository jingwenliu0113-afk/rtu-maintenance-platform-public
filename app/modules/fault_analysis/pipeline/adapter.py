"""
LBNL 原始欄位 → canonical 欄位的 adapter（docs/03 第 4.2、5 節）。

原始欄名只允許出現在這個檔案；其他程式與其他模組一律使用 canonical 欄名。
對照表同時輸出成 data_factory/releases/draft-v001/m3/column_mapping.yaml。
"""

import json
from pathlib import Path
from typing import Any, Iterator

import numpy as np
import pandas as pd

from app.modules.fault_analysis.domain import REQUIRED_NUMERIC_FIELDS

PROJECT_ROOT = Path(__file__).resolve().parents[4]
RELEASE_DIR = PROJECT_ROOT / "data_factory" / "releases" / "draft-v001" / "m3"
MANIFEST_PATH = RELEASE_DIR / "data_manifest.jsonl"

DATASET_ID = "lbnl-rtu-experimental-v1"
SOURCE_TIMEZONE = "America/New_York"   # ORNL 實驗設施位於美國田納西州；資料每天 07:00 開機，判定為當地時間
WINDOW_MINUTES = 120
TRAIN_STRIDE_MINUTES = 30              # 只在 train 內用重疊時窗增加樣本；評估一律不重疊
EVAL_STRIDE_MINUTES = 120
FAN_ON_WATT = 100.0                    # 風機功率雙峰：關機約 19 W、運轉約 1,700–1,900 W（train 分布）
COMPRESSOR_ON_WATT = 500.0             # 兩台壓縮機合計；關機約 3–6 W，運轉 > 2,000 W（train 分布）


def f_to_c(values: pd.Series) -> pd.Series:
    return (values - 32.0) * 5.0 / 9.0


COLUMN_MAPPING: list[dict[str, Any]] = [
    {"canonical": "timestamp", "source": "Datetime", "unit": "local time (no offset)",
     "transform": f"localize to {SOURCE_TIMEZONE}, output ISO 8601 with offset",
     "missing": "DST ambiguous/nonexistent minutes are dropped"},
    {"canonical": "outdoor_air_temp_c", "source": "RTU_OA_TEMP", "unit": "degF",
     "transform": "(F - 32) * 5 / 9", "missing": "keep as null; quality check decides"},
    {"canonical": "return_air_temp_c", "source": "RTU_RA_TEMP", "unit": "degF",
     "transform": "(F - 32) * 5 / 9", "missing": "string NAN → null (not logged while fan is off)"},
    {"canonical": "mixed_air_temp_c", "source": "RTU_MA_TEMP", "unit": "degF",
     "transform": "(F - 32) * 5 / 9", "missing": "keep as null"},
    {"canonical": "supply_air_temp_c", "source": "RTU_SA_TEMP", "unit": "degF",
     "transform": "(F - 32) * 5 / 9", "missing": "string NAN → null (not logged while fan is off)"},
    {"canonical": "oa_damper_command_pct", "source": "RTU_OA_DMPR_DM", "unit": "percent 0-100",
     "transform": "none", "missing": "keep as null",
     "note": "logged damper signal; in OA_damper_stuck files it stays at the stuck position"},
    {"canonical": "fan_status", "source": "RTU_SA_FAN_WATT", "unit": "W",
     "transform": f"DERIVED: 1 if watt > {FAN_ON_WATT:g} else 0", "missing": "keep as null",
     "note": "derived from fan power, not a native status point (disclosed estimate)"},
    {"canonical": "cooling_call", "source": "RTU_COMP_WATT_1 + RTU_COMP_WATT_2", "unit": "W",
     "transform": f"DERIVED: 1 if sum > {COMPRESSOR_ON_WATT:g} else 0", "missing": "keep as null",
     "note": "compressor running, not the controller's cooling call (disclosed estimate)"},
    {"canonical": "economizer_enabled", "source": None, "unit": None,
     "transform": "NOT MAPPED", "missing": "always null; reported as OPTIONAL_FIELD_MISSING",
     "note": "no source point in the LBNL experimental files; never filled with a constant"},
]


def load_manifest() -> list[dict[str, Any]]:
    with MANIFEST_PATH.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def manifest_rows(splits: set[str]) -> list[dict[str, Any]]:
    """只回傳指定 split 的 case files；呼叫端必須明確指定，避免誤讀 test。"""
    unknown = splits - {"train", "validation", "test"}
    if unknown:
        raise ValueError(f"unknown split: {unknown}")
    return [row for row in load_manifest() if row["split"] in splits]


def load_case_file(path: Path) -> pd.DataFrame:
    raw = pd.read_csv(path, na_values=["NAN", "NaN", ""])
    timestamps = pd.to_datetime(raw["Datetime"]).dt.tz_localize(
        SOURCE_TIMEZONE, ambiguous="NaT", nonexistent="NaT")
    frame = pd.DataFrame({
        "timestamp": timestamps,
        "outdoor_air_temp_c": f_to_c(raw["RTU_OA_TEMP"]),
        "return_air_temp_c": f_to_c(raw["RTU_RA_TEMP"]),
        "mixed_air_temp_c": f_to_c(raw["RTU_MA_TEMP"]),
        "supply_air_temp_c": f_to_c(raw["RTU_SA_TEMP"]),
        "oa_damper_command_pct": raw["RTU_OA_DMPR_DM"].astype(float),
        "fan_status": np.where(raw["RTU_SA_FAN_WATT"].isna(), np.nan,
                               (raw["RTU_SA_FAN_WATT"] > FAN_ON_WATT).astype(float)),
        "cooling_call": np.where((raw["RTU_COMP_WATT_1"] + raw["RTU_COMP_WATT_2"]).isna(), np.nan,
                                 ((raw["RTU_COMP_WATT_1"] + raw["RTU_COMP_WATT_2"]) > COMPRESSOR_ON_WATT).astype(float)),
    })
    return frame.dropna(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)


def to_observations(frame: pd.DataFrame) -> list[dict[str, Any]]:
    """DataFrame → API 的 observations（缺值為 None，溫度四捨五入到 0.01）。"""
    observations = []
    for row in frame.itertuples(index=False):
        item: dict[str, Any] = {"timestamp": row.timestamp.isoformat()}
        for name in REQUIRED_NUMERIC_FIELDS:
            value = getattr(row, name)
            item[name] = None if pd.isna(value) else round(float(value), 2)
        observations.append(item)
    return observations


def iter_windows(frame: pd.DataFrame, stride_minutes: int, operating_only: bool = True
                 ) -> Iterator[tuple[pd.Timestamp, pd.DataFrame]]:
    """
    切出 WINDOW_MINUTES 長的時窗（依時間戳，不依列數，避免跨越資料缺口）。
    operating_only=True 時只保留風機整段運轉中的時窗（關機時沒有回風／送風溫度，無法判斷）。
    回傳 (時窗起點, 時窗資料)。
    """
    if frame.empty:
        return
    window = pd.Timedelta(minutes=WINDOW_MINUTES)
    stride = pd.Timedelta(minutes=stride_minutes)
    start = frame["timestamp"].iloc[0].floor("h")
    end = frame["timestamp"].iloc[-1]
    while start + window <= end + pd.Timedelta(minutes=1):
        piece_start = start
        piece = frame[(frame["timestamp"] >= start) & (frame["timestamp"] < start + window)]
        start += stride
        if len(piece) < WINDOW_MINUTES * 0.95:
            continue
        if operating_only and (piece["fan_status"] != 1).any():
            continue
        yield piece_start, piece


def window_id(archive_member: str, start: pd.Timestamp) -> str:
    """例：OA_damper_stuck_050_Fall_2020_20200919T0900（時窗起點，當地時間）。"""
    return f"{Path(archive_member).stem}_{start:%Y%m%dT%H%M}"
