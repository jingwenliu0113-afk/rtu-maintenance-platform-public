"""
M3 感測資料入口（組長 M3 計畫第 2、3 項）：CSV 匯入的解析，以及從 telemetry_readings 抓事發前兩小時的資料。

判斷標準、品質檢查、模型都不在這裡：這裡只把資料準備好，交給現有的 service.analyze。
- 匯入只擋「檔案本身不對」（欄位、時區、單位、值的格式），範圍門檻直接用 QUALITY_RULES，不另訂一份；
  筆數夠不夠、取樣間隔對不對仍由 check_quality 判，5 分鐘一筆的資料可以匯入，但分析時會被擋下。
- 不補值：來源沒有的訊號存 NULL。
- 事發時間只有日期、缺設備、沒有資料時不硬抓，回傳 problem，由 service 留下 unknown 紀錄並寫明原因。
"""

import csv
import io
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import psycopg

from app.common.errors import ApiError
from app.modules.fault_analysis import store
from app.modules.fault_analysis.domain import (
    MODULE,
    NUMERIC_FIELDS,
    OPTIONAL_FIELDS,
    PERCENT_FIELDS,
    STATUS_FIELDS,
    TEMPERATURE_FIELDS,
)
from app.modules.fault_analysis.quality import COOLING_FIELD, QUALITY_RULES, _parse_timestamp

IMPORT_VERSION = "telemetry-import-v1"
WINDOW_MINUTES = 120
MAX_CSV_BYTES = 10 * 1024 * 1024   # 每分鐘一筆約 3 個月的量
MAX_REPORTED_ERRORS = 20

# 來源沒有這兩個訊號是合法的：cooling_call 整段缺會走降級判斷，economizer_enabled 本來就是選填
ABSENT_ALLOWED = (COOLING_FIELD,) + OPTIONAL_FIELDS
ALL_COLUMNS = ("timestamp",) + NUMERIC_FIELDS
REQUIRED_COLUMNS = tuple(name for name in ALL_COLUMNS if name not in ABSENT_ALLOWED)

SOURCE_DATASET = "telemetry_readings"   # 找不到資料時，紀錄上的資料版本


def _reject(code: str, message: str, **details: Any) -> ApiError:
    return ApiError(400, code, message, module=MODULE, details=details)


def _check_header(columns: list[str]) -> None:
    missing = [name for name in REQUIRED_COLUMNS if name not in columns]
    unknown = [name for name in columns if name not in ALL_COLUMNS]
    repeated = sorted({name for name in columns if columns.count(name) > 1})
    if missing or unknown or repeated:
        raise _reject("TELEMETRY_CSV_COLUMNS", "CSV 欄位不符合固定格式，整份沒有匯入",
                      missing_columns=missing, unknown_columns=unknown, repeated_columns=repeated,
                      expected_columns=list(ALL_COLUMNS))


def _number_problem(name: str, value: float) -> str | None:
    """值合不合理：範圍門檻跟品質檢查是同一份，華氏溫度在這裡就擋下。"""
    if not math.isfinite(value):
        return "必須是數字"
    if name in TEMPERATURE_FIELDS and not QUALITY_RULES["temp_min_c"] <= value <= QUALITY_RULES["temp_max_c"]:
        return "超出攝氏合理範圍，可能是單位錯誤"
    if name in PERCENT_FIELDS and not 0 <= value <= 100:
        return "必須介於 0–100"
    if name in STATUS_FIELDS and value not in (0.0, 1.0):
        return "只能是 0 或 1"
    return None


def _parse_row(line: int, row: dict[str | None, Any], errors: list[dict[str, Any]]) -> dict[str, Any]:
    def problem(column: str, message: str) -> None:
        errors.append({"line": line, "column": column, "message": message})

    if None in row or None in row.values():
        problem("", "這一行的欄位數量跟表頭不一樣")
        return {}
    reading: dict[str, Any] = {name: None for name in NUMERIC_FIELDS}
    reading["observed_at"] = _parse_timestamp(row["timestamp"].strip())
    if reading["observed_at"] is None:
        problem("timestamp", "時間戳缺漏、格式錯誤或沒有時區（要 ISO 8601 帶時區）")
    for name in NUMERIC_FIELDS:
        text = (row.get(name) or "").strip()
        if not text:
            continue
        try:
            value = float(text)
        except ValueError:
            problem(name, "必須是數字")
            continue
        message = _number_problem(name, value)
        if message:
            problem(name, message)
        else:
            reading[name] = int(value) if name in STATUS_FIELDS else value
    return reading


def parse_csv(content: bytes) -> list[dict[str, Any]]:
    """
    把上傳的 CSV 轉成要寫入的資料；有任何問題就整份不收（ApiError 400），不會只匯入一部分。
    回傳的每一筆：observed_at（帶時區的 datetime）加 canonical 數值欄位，空格是 None。
    """
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _reject("TELEMETRY_CSV_ENCODING", "CSV 要用 UTF-8 編碼") from None
    reader = csv.DictReader(io.StringIO(text, newline=""))
    columns = [(name or "").strip() for name in reader.fieldnames or []]
    if not columns:
        raise _reject("TELEMETRY_CSV_EMPTY", "CSV 是空的")
    _check_header(columns)
    reader.fieldnames = columns

    readings: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    try:
        for row in reader:
            readings.append(_parse_row(reader.line_num, row, errors))
    except csv.Error as error:
        raise _reject("TELEMETRY_CSV_ROWS", "CSV 格式錯誤，整份沒有匯入", error_count=1,
                      errors=[{"line": reader.line_num, "column": "", "message": str(error)}]) from None
    if errors:
        raise _reject("TELEMETRY_CSV_ROWS", f"CSV 有 {len(errors)} 個問題，整份沒有匯入", error_count=len(errors),
                      errors=errors[:MAX_REPORTED_ERRORS])
    if not readings:
        raise _reject("TELEMETRY_CSV_EMPTY", "CSV 只有表頭，沒有資料")
    return readings


@dataclass
class TelemetryWindow:
    """按下按鈕時找到的資料。problem 不是 None 就是找不到資料，內容是給人看的原因。"""
    site_code: str | None = None
    asset_id: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    observations: list[dict[str, Any]] = field(default_factory=list)
    telemetry_dataset_id: str = SOURCE_DATASET
    is_demo: bool = False
    problem: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def telemetry_window_id(self) -> str:
        where = f"{self.site_code}/{self.asset_id}"
        return f"{where}/{self.end.isoformat()}" if self.end else where


def find_window(conn: psycopg.Connection, case_id: str) -> TelemetryWindow:
    """依案件的設備和事發時間，抓事發前兩小時的資料（不含事發當下那一分鐘）。"""
    fields, precision = store.case_intake(conn, case_id)
    if fields is None:
        return TelemetryWindow(problem="這個案件還沒有報修資料，不知道要查哪台設備、哪個時間")

    window = TelemetryWindow(site_code=fields.get("site_code"), asset_id=fields.get("asset_id"))
    if not window.site_code:
        window.problem = "報修資料沒有地點，不知道要查哪台設備"
    elif not window.asset_id:
        window.problem = "報修資料沒有設備編號，不知道要查哪台設備"
    elif not fields.get("observed_at"):
        window.problem = "報修資料沒有事發時間，不知道要查哪一段資料"
    elif (observed_at := _parse_timestamp(fields["observed_at"])) is None:
        window.problem = "報修資料的事發時間格式不對或沒有時區，不知道要查哪一段資料"
    elif precision == "day":
        window.problem = "報修的事發時間只講到日期，沒有幾點，抓不出事發前兩小時的資料"
    else:
        window.end = observed_at
        window.start = observed_at - timedelta(minutes=WINDOW_MINUTES)
        rows = store.readings_between(conn, window.site_code, window.asset_id, window.start, window.end)
        if rows:
            window.observations = [_observation(row) for row in rows]
            window.telemetry_dataset_id = "+".join(sorted({row["telemetry_dataset_id"] for row in rows}))
            window.is_demo = any(row["is_demo"] for row in rows)
            if precision == "approx":
                window.notes.append("報修的事發時間是約略的，抓到的這兩小時可能跟實際發生的時間有落差")
        else:
            window.problem = _no_rows_reason(conn, window)
    return window


def _no_rows_reason(conn: psycopg.Connection, window: TelemetryWindow) -> str:
    device = f"{window.site_code} {window.asset_id}"
    first, last = store.readings_range(conn, window.site_code, window.asset_id)
    if first is None:
        return f"資料庫沒有 {device} 的感測資料"
    return (f"{device} 事發前兩小時沒有感測資料"
            f"（現有資料範圍 {first.isoformat(timespec='minutes')} 到 {last.isoformat(timespec='minutes')}）")


def _observation(row: dict[str, Any]) -> dict[str, Any]:
    """資料表的一列轉成 service.analyze 的格式；沒有的訊號留 None，不補值。"""
    return {"timestamp": row["observed_at"].isoformat(), **{name: row[name] for name in NUMERIC_FIELDS}}
