"""
資料品質檢查（docs/03 第 4.2、5、9 節）。

檢查不過（status="fail"）時，分析一律輸出 unknown，不送進規則或模型硬判。
對應契約第 5 節的六種拒答情境：缺欄、單位錯誤、時間戳倒序、極端離群、過短時窗、全常數訊號；
另外擋下取樣間隔／時間跨度與訓練資料不同的分布外輸入。
門檻寫在 QUALITY_RULES 並帶版本號；修改要記錄在 model card。

例外：整段沒有冷卻資料、其他檢查都過關時，degrade_for_missing_cooling 會把報告改成 warn，
service 改走降級判斷（只判 R1、R3，REPORT 第 8 節）。check_quality 本身與門檻都不變。
"""

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from app.modules.fault_analysis.domain import (
    FIELD_NAMES_ZH,
    NUMERIC_FIELDS,
    OPTIONAL_FIELDS,
    PERCENT_FIELDS,
    REQUIRED_NUMERIC_FIELDS,
    STATUS_FIELDS,
    TEMPERATURE_FIELDS,
)

QUALITY_RULES = {
    "version": "quality-v4",
    # 筆數、取樣間隔、時間跨度都跟訓練時窗一致（pipeline/adapter.py：每分鐘一筆、2 小時＝120 分鐘、至少 95% 的筆數）。
    # quality-v4（10/1，組長審查 PR #22）是為了跟訓練時窗對齊而改，不是依那 14 個品質反例調整的。
    "min_rows": 114,                 # 120 分鐘 × 95%；不到就拒答
    "max_missing_ratio": 0.10,       # 整個時窗的缺值比例上限
    "max_field_missing_ratio": 0.20, # 單一欄位缺值比例上限
    "temp_min_c": -40.0,             # 攝氏合理範圍，超出多半是華氏或單位錯誤
    "temp_max_c": 60.0,
    "max_temp_step_c": 15.0,         # 相鄰兩筆溫度跳動上限（極端離群／突波）
    # 混合空氣＝外氣與回風混合，溫度應介於兩者之間。超出容許值的列太多，多半是單位或感測錯誤。
    # 容許值由 train＋validation 真實資料決定：3°C 時 432 個運轉時窗沒有任何一列超出。
    "mixing_tolerance_c": 3.0,
    "max_mixing_violation_ratio": 0.2,
    # 模型用「每分鐘一筆、2 小時」的時窗訓練；取樣太稀或時間跨度太長屬於分布外輸入。
    # train＋validation 的時窗取樣間隔都是 1 分鐘、跨度 119 分鐘。
    "max_median_interval_min": 1.5,  # 每分鐘一筆（容許些微抖動）；每 4 分鐘一筆會被擋下
    "max_window_span_min": 120,      # 第一筆到最後一筆不超過 2 小時
}

COOLING_FIELD = "cooling_call"


@dataclass
class QualityReport:
    status: str                      # pass | warn | fail
    row_count: int
    missing_ratio: float
    issues: list[dict[str, Any]] = field(default_factory=list)
    # 清理後的數值欄位（缺值為 None），給特徵計算用
    series: dict[str, list[float | None]] = field(default_factory=dict)
    timestamps: list[datetime] = field(default_factory=list)
    cooling_unavailable: bool = False  # True：整段沒有冷卻資料，service 要走降級判斷

    @property
    def passed(self) -> bool:
        return self.status != "fail"

    def to_data(self) -> dict[str, Any]:
        """放進 API data.data_quality 的內容。"""
        return {
            "status": self.status,
            "missing_ratio": round(self.missing_ratio, 4),
            "row_count": self.row_count,
            "rules_version": QUALITY_RULES["version"],
            "issues": list(self.issues),
        }


def _issue(code: str, message: str, severity: str = "fail", field_name: str | None = None) -> dict[str, Any]:
    issue: dict[str, Any] = {"code": code, "message": message, "severity": severity}
    if field_name:
        issue["field"] = field_name
    return issue


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None if value is None else float(value)
    if isinstance(value, (int, float)):
        number = float(value)
        return None if number != number else number  # NaN 視為缺值
    return None


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def check_quality(observations: list[dict[str, Any]]) -> QualityReport:
    rules = QUALITY_RULES
    rows = len(observations)
    if rows == 0:
        return QualityReport("fail", 0, 1.0, [_issue("NO_OBSERVATIONS", "沒有提供任何感測資料")])

    issues: list[dict[str, Any]] = []
    series: dict[str, list[float | None]] = {}
    total_missing = 0
    invalid_type = False

    for name in NUMERIC_FIELDS:
        values: list[float | None] = []
        for row in observations:
            raw = row.get(name)
            number = _to_float(raw)
            if raw is not None and number is None:
                invalid_type = True
            values.append(number)
        series[name] = values
        missing = sum(v is None for v in values)
        zh = FIELD_NAMES_ZH[name]
        if name in OPTIONAL_FIELDS:
            if missing == rows:
                issues.append(_issue("OPTIONAL_FIELD_MISSING", f"未提供{zh}，判斷時不使用", severity="warn", field_name=name))
            continue
        total_missing += missing
        if missing == rows:
            issues.append(_issue("MISSING_FIELD", f"缺少欄位：{zh}（{name}）", field_name=name))
        elif missing / rows > rules["max_field_missing_ratio"]:
            issues.append(_issue("FIELD_MISSING_RATIO_HIGH", f"{zh} 缺值比例過高", field_name=name))

    if invalid_type:
        issues.append(_issue("INVALID_VALUE_TYPE", "感測值必須是數字"))

    timestamps = [_parse_timestamp(row.get("timestamp")) for row in observations]
    if any(ts is None for ts in timestamps):
        issues.append(_issue("INVALID_TIMESTAMP", "時間戳缺漏、格式錯誤或沒有時區", field_name="timestamp"))
    elif any(later <= earlier for earlier, later in zip(timestamps, timestamps[1:])):
        issues.append(_issue("TIMESTAMP_NOT_INCREASING", "時間戳沒有依序遞增（倒序或重複）", field_name="timestamp"))
    elif rows > 1:
        gaps = sorted((later - earlier).total_seconds() / 60 for earlier, later in zip(timestamps, timestamps[1:]))
        if gaps[len(gaps) // 2] > rules["max_median_interval_min"]:
            issues.append(_issue("SAMPLING_INTERVAL_TOO_LONG",
                                 f"取樣間隔過大（中位數 {gaps[len(gaps) // 2]:.0f} 分鐘），模型只適用每分鐘資料"))
        if (timestamps[-1] - timestamps[0]).total_seconds() / 60 > rules["max_window_span_min"]:
            issues.append(_issue("WINDOW_SPAN_TOO_LONG", f"時窗跨度超過 {rules['max_window_span_min']:g} 分鐘，模型只適用 2 小時的時窗"))

    if rows < rules["min_rows"]:
        issues.append(_issue("WINDOW_TOO_SHORT", f"時窗過短：{rows} 筆，至少需要 {rules['min_rows']} 筆"))

    for name in TEMPERATURE_FIELDS:
        present = [v for v in series[name] if v is not None]
        if not present:
            continue
        zh = FIELD_NAMES_ZH[name]
        if min(present) < rules["temp_min_c"] or max(present) > rules["temp_max_c"]:
            issues.append(_issue("TEMPERATURE_OUT_OF_RANGE", f"{zh} 超出攝氏合理範圍，可能是單位錯誤", field_name=name))
            continue
        steps = [abs(b - a) for a, b in zip(series[name], series[name][1:]) if a is not None and b is not None]
        if steps and max(steps) > rules["max_temp_step_c"]:
            issues.append(_issue("EXTREME_OUTLIER", f"{zh} 出現不合理的突波", field_name=name))

    for name in PERCENT_FIELDS:
        present = [v for v in series[name] if v is not None]
        if present and (min(present) < 0 or max(present) > 100):
            issues.append(_issue("PERCENT_OUT_OF_RANGE", f"{FIELD_NAMES_ZH[name]} 必須介於 0–100", field_name=name))
        elif present and max(present) <= 1 and any(0 < v < 1 for v in present):
            # 真實資料沒有任何時窗的風門最大值 ≤ 1；出現 0.35 這類值多半是用 0–1 比例而不是百分比
            issues.append(_issue("PERCENT_SCALE_SUSPECT", f"{FIELD_NAMES_ZH[name]} 疑似用 0–1 比例，應為 0–100 百分比",
                                 field_name=name))

    for name in STATUS_FIELDS:
        present = [v for v in series[name] if v is not None]
        if any(v not in (0.0, 1.0) for v in present):
            issues.append(_issue("STATUS_NOT_BINARY", f"{FIELD_NAMES_ZH[name]} 只能是 0 或 1", field_name=name))

    tolerance = rules["mixing_tolerance_c"]
    checked = violated = 0
    for oat, rat, mat in zip(series["outdoor_air_temp_c"], series["return_air_temp_c"], series["mixed_air_temp_c"]):
        if oat is None or rat is None or mat is None:
            continue
        checked += 1
        violated += not (min(oat, rat) - tolerance <= mat <= max(oat, rat) + tolerance)
    if checked and violated / checked > rules["max_mixing_violation_ratio"]:
        issues.append(_issue("MIXING_INCONSISTENT",
                             "混合空氣溫度不在外氣與回風之間，疑似單位錯誤或感測器異常"))

    constant = [name for name in TEMPERATURE_FIELDS
                if len({v for v in series[name] if v is not None}) == 1]
    if len(constant) == len(TEMPERATURE_FIELDS):
        issues.append(_issue("CONSTANT_SIGNAL", "所有溫度訊號都是常數，疑似感測或傳輸異常"))
    for name in constant if len(constant) < len(TEMPERATURE_FIELDS) else []:
        issues.append(_issue("FIELD_CONSTANT", f"{FIELD_NAMES_ZH[name]} 在整個時窗沒有變化", severity="warn", field_name=name))

    missing_ratio = total_missing / (rows * len(REQUIRED_NUMERIC_FIELDS))
    if missing_ratio > rules["max_missing_ratio"] and not any(i["code"] == "MISSING_FIELD" for i in issues):
        issues.append(_issue("MISSING_RATIO_HIGH", "整個時窗的缺值比例過高"))

    if any(i["severity"] == "fail" for i in issues):
        status = "fail"
    elif issues:
        status = "warn"
    else:
        status = "pass"
    return QualityReport(status, rows, missing_ratio, issues, series, [ts for ts in timestamps if ts])


def degrade_for_missing_cooling(report: QualityReport) -> QualityReport:
    """
    唯一不合格的項目是「cooling_call 整段缺」時，回傳可以走降級判斷的新報告；其餘情況原封不動回傳同一個物件。

    缺整欄時 check_quality 不做「整個時窗缺值比例」檢查，這裡只算另外 6 欄、照樣守 10% 上限，
    不會因為走降級就放寬品質標準；超過上限時補上那一項，維持 fail。
    """
    fails = [issue for issue in report.issues if issue["severity"] == "fail"]
    if [(issue["code"], issue.get("field")) for issue in fails] != [("MISSING_FIELD", COOLING_FIELD)]:
        return report
    others = [name for name in REQUIRED_NUMERIC_FIELDS if name != COOLING_FIELD]
    missing = sum(value is None for name in others for value in report.series[name])
    missing_ratio = missing / (report.row_count * len(others))
    if missing_ratio > QUALITY_RULES["max_missing_ratio"]:
        return replace(report, issues=[*report.issues, _issue("MISSING_RATIO_HIGH", "整個時窗的缺值比例過高")])
    downgraded = _issue("COOLING_DATA_UNAVAILABLE", "整段沒有冷卻資料，改用降級判斷：只判 R1、R3，R2 未檢查",
                        severity="warn", field_name=COOLING_FIELD)
    issues = [downgraded if issue["severity"] == "fail" else issue for issue in report.issues]
    return replace(report, status="warn", missing_ratio=missing_ratio, issues=issues, cooling_unavailable=True)
