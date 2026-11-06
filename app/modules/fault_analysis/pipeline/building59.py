"""
LBNL Building 59（組長 M3 計畫第 5 項）：真實大樓資料轉成固定格式，走未修改的 service.analyze 離線統計。

    python -m app.modules.fault_analysis.pipeline.building59 --data-dir "<解壓目錄>/Bldg59_clean data" --out-dir <輸出目錄>

- 這棟大樓沒有標準答案，只能統計判成什麼、多少段拒答，不能寫準確率。結果不進 REPORT、MODEL_CARD。
- 原始欄名只出現在這個檔案（跟 adapter.py 一樣）。真實資料不進 git，輸出也不放進 repo。
- 不補值（docs/03 第 4.2 節）：cooling_call、economizer_enabled 來源沒有，留空；缺的分鐘不內插，
  認定是整理時補上去的值改回缺值。夠不夠判斷一律交給 check_quality，這裡不預先篩段、不改門檻。

時間（下面都是看過實際資料才定的，佐證寫在 Building59_本機實跑紀錄.md）：
- 檔案時鐘當 UTC，不是當地時間：日射量一年四季都在檔案時鐘 20:30 最高（Berkeley 太陽正午約 20:10 UTC），
  外氣溫度跟氣象檔同一個時鐘，三年的日光節約切換日都是滿 24 小時。這是由資料推得，說明文件沒有寫。
- 兩小時一段用 UTC 的格子切（00、02…），日光節約切換那天不會切出 1 或 3 小時的段。

認定成缺值的值（整理時缺值被補 0 且沒有標記）：
- 溫度剛好 0°F：這棟大樓不可能，而且只出現在同一批時間點。
- 風機轉速 <= 0：-25 是不可能的轉速；真的停機讀值是 1–5%，所以剛好 0 也不是停機。
- 風門 0%：只有確定關機時才留著。風機運轉時風門幾乎不到 0（四台合計 745 筆，佔 0.014%），
  而且成塊出現，分不出是真的全關還是補值，當缺值；風機狀態不明時同樣當缺值。

同一分鐘有多筆（整理時留下的重取樣痕跡，還有 54 列帶秒數）：先對齊到分鐘、去掉上面的缺值，
剩下的值一樣就留，不一樣就當缺值，不挑其中一筆。
"""

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterator

import pandas as pd

from app.modules.fault_analysis import service
from app.modules.fault_analysis.domain import UNKNOWN
from app.modules.fault_analysis.pipeline.adapter import WINDOW_MINUTES, f_to_c, to_observations
from app.modules.fault_analysis.telemetry import ALL_COLUMNS

DATASET_ID = "lbnl-building59-v1"
SOURCE_DOI = "doi:10.7941/D1N33Q"
SOURCE_TIMEZONE = "UTC"
SITE_TIMEZONE = "America/Los_Angeles"
RTUS = ("rtu_001", "rtu_002", "rtu_003", "rtu_004")

FAN_ON_PCT = 15.0   # 轉速雙峰：停機 1–5%、運轉 30% 以上；5–30% 四台合計只有 49 筆，門檻取在空區

ISO_FORMAT = "%Y-%m-%d %H:%M:%S"
SLASH_FORMAT = "%Y/%m/%d %H:%M"   # 說明文件寫 %m/%d/%Y，實際不是
SOURCES = {   # canonical 欄位 → (檔名, 欄名字尾, 日期格式)
    "supply_air_temp_c": ("rtu_sa_t.csv", "sa_temp", ISO_FORMAT),
    "return_air_temp_c": ("rtu_ra_t.csv", "ra_temp", SLASH_FORMAT),
    "mixed_air_temp_c": ("rtu_ma_t.csv", "ma_temp", SLASH_FORMAT),
    "outdoor_air_temp_c": ("rtu_oa_t.csv", "oa_temp", SLASH_FORMAT),
    "oa_damper_command_pct": ("rtu_oa_damper.csv", "oadmpr_pct", SLASH_FORMAT),   # 來源是開度回授，不是命令
    "fan_status": ("rtu_fan_spd.csv", "sf_vfd_spd_fbk_tn", ISO_FORMAT),           # sf 是送風機，rf 是回風機
}
TEMPERATURE_COLUMNS = ("supply_air_temp_c", "return_air_temp_c", "mixed_air_temp_c", "outdoor_air_temp_c")

REASON_FAN = "風機未運轉或運轉資料不足"
REASON_NO_RULE_HIT = "降級判斷跑完，R1、R3 都沒中（R2 未檢查）"
REASON_R3_UNOBSERVABLE = "R3 成立但外氣都高於切換點，看不出來"


def _read_stream(data_dir: Path, rtu: str, name: str) -> pd.Series:
    """一個感測點一條序列，索引是對齊到分鐘的檔案時鐘（可能重複，之後處理）。"""
    filename, suffix, date_format = SOURCES[name]
    column = f"{rtu}_{suffix}"
    frame = pd.read_csv(data_dir / filename, usecols=["date", column], low_memory=False)
    stamps = pd.to_datetime(frame["date"], format=date_format).dt.floor("min")
    return pd.Series(frame[column].to_numpy(dtype=float), index=pd.DatetimeIndex(stamps), name=name)


def _one_value_per_minute(values: pd.Series) -> tuple[pd.Series, int]:
    grouped = values.groupby(level=0)
    conflict = grouped.nunique() > 1
    return grouped.first().mask(conflict), int(conflict.sum())


def load_rtu_with_report(data_dir: Path, rtu: str) -> tuple[pd.DataFrame, dict[str, int]]:
    """回傳固定格式的 DataFrame 和清理報告（改成缺值的各有幾筆）。任一檔有分鐘就有一列，其他檔沒有的欄位是缺值。"""
    report: Counter[str] = Counter()
    streams: dict[str, pd.Series] = {}
    for name in SOURCES:
        values = _read_stream(Path(data_dir), rtu, name)
        if name in TEMPERATURE_COLUMNS:
            filled = values == 0
            report["temperature_zero"] += int(filled.sum())
            values = values.mask(filled)
        elif name == "fan_status":
            impossible = values <= 0
            report["fan_impossible"] += int(impossible.sum())
            values = values.mask(impossible)
        streams[name], conflicts = _one_value_per_minute(values)
        report["same_minute_conflicts"] += conflicts

    merged = pd.DataFrame(streams).sort_index()
    fan_speed = merged["fan_status"]
    merged["fan_status"] = (fan_speed >= FAN_ON_PCT).astype(float).where(fan_speed.notna())
    damper_zero = merged["oa_damper_command_pct"] == 0
    really_closed = damper_zero & (merged["fan_status"] == 0)
    report["damper_zero_kept"] = int(really_closed.sum())
    report["damper_zero_missing"] = int((damper_zero & ~really_closed).sum())
    merged["oa_damper_command_pct"] = merged["oa_damper_command_pct"].mask(damper_zero & ~really_closed)
    merged[list(TEMPERATURE_COLUMNS)] = merged[list(TEMPERATURE_COLUMNS)].apply(f_to_c)

    merged["timestamp"] = merged.index.tz_localize(SOURCE_TIMEZONE).tz_convert(SITE_TIMEZONE)
    merged["cooling_call"] = float("nan")          # 來源沒有，不補
    merged["economizer_enabled"] = float("nan")    # 來源沒有，不補
    report["rows"] = len(merged)
    return merged[list(ALL_COLUMNS)].reset_index(drop=True), dict(report)


def load_rtu(data_dir: Path, rtu: str) -> pd.DataFrame:
    return load_rtu_with_report(data_dir, rtu)[0]


def write_fixed_format(frame: pd.DataFrame, target: Path) -> None:
    """輸出匯入接口收的 CSV：timestamp 帶時區，缺值留空。"""
    output = frame.copy()
    output["timestamp"] = [moment.isoformat() for moment in frame["timestamp"]]
    output.to_csv(target, index=False, columns=list(ALL_COLUMNS), float_format="%.2f", lineterminator="\n")


def iter_segments(frame: pd.DataFrame) -> Iterator[tuple[pd.Timestamp, list[dict[str, Any]]]]:
    """
    不重疊的兩小時段（UTC 格子），範圍內每段都回傳，沒有資料的段 observations 是空的，交給 check_quality 擋。
    跟 adapter.iter_windows 不同，這裡不先篩風機或筆數：要統計的正是每一段為什麼不能判。結尾不滿兩小時的不算一段。
    """
    if frame.empty:
        return
    window = f"{WINDOW_MINUTES}min"
    utc = frame["timestamp"].dt.tz_convert("UTC")
    slots = utc.dt.floor(window)
    grouped = dict(tuple(frame.groupby(slots)))
    end = (utc.iloc[-1] + pd.Timedelta(minutes=1)).floor(window)
    for start in pd.date_range(slots.iloc[0], end, freq=window, inclusive="left"):
        piece = grouped.get(start)
        yield start, [] if piece is None else to_observations(piece)


def segment_row(rtu: str, start: Any, record: dict[str, Any]) -> dict[str, Any]:
    """一段判斷結果的摘要。reason 只有 unknown 才有；品質擋下時是實際不合格的代碼，不另外分類。"""
    fails = sorted({issue["code"] for issue in record["data_quality"]["issues"]
                    if issue["severity"] == "fail" and issue.get("field") != "cooling_call"})
    baseline = record["baseline"] or {}
    reason = None
    if record["label"] == UNKNOWN:
        if fails:
            reason = "+".join(fails)
        elif record["method"] != "rule_based_degraded":
            reason = REASON_FAN
        elif baseline["rule"] == "R3":
            reason = REASON_R3_UNOBSERVABLE
        else:
            reason = REASON_NO_RULE_HIT
    features = record["features"] or {}
    return {"rtu": rtu, "start": str(start), "label": record["label"], "method": record["method"], "reason": reason,
            "rule": baseline.get("rule"), "damper_mean_pct": features.get("damper_mean_pct")}


def _tally(rows: list[dict[str, Any]]) -> dict[str, Any]:
    r1_positions = (str(round(float(row["damper_mean_pct"]), 1)) for row in rows if row["rule"] == "R1")
    return {
        "segments": len(rows),
        "unknown": sum(row["label"] == UNKNOWN for row in rows),
        "label": dict(Counter(row["label"] for row in rows)),
        "method": dict(Counter(row["method"] for row in rows)),
        "unknown_reason": dict(Counter(row["reason"] for row in rows if row["reason"])),
        "r1_damper_mean_pct": dict(Counter(r1_positions)),
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    summary = {"all": _tally(rows)}
    for rtu in sorted({row["rtu"] for row in rows}):
        summary[rtu] = _tally([row for row in rows if row["rtu"] == rtu])
    return summary


def analyze_rtu(frame: pd.DataFrame, rtu: str) -> list[dict[str, Any]]:
    rows = []
    for start, observations in iter_segments(frame):
        window_id = f"{rtu}_{start:%Y%m%dT%H%MZ}"
        record = service.analyze("offline-building59", DATASET_ID, window_id, observations, [])
        rows.append(segment_row(rtu, start, record))
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Building 59 轉成固定格式，走 service.analyze 離線統計")
    parser.add_argument("--data-dir", type=Path, required=True, help="Bldg59_clean data 目錄")
    parser.add_argument("--out-dir", type=Path, required=True, help="輸出目錄（不要放在 repo 裡）")
    args = parser.parse_args(argv)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    cleaning = {}
    for rtu in RTUS:
        frame, cleaning[rtu] = load_rtu_with_report(args.data_dir, rtu)
        write_fixed_format(frame, args.out_dir / f"{rtu}.csv")
        rows.extend(analyze_rtu(frame, rtu))
        print(rtu, cleaning[rtu], file=sys.stderr)

    with (args.out_dir / "segments.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    result = {"cleaning": cleaning, "summary": summarize(rows)}
    (args.out_dir / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"]["all"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
