"""
時窗特徵（規則版與 AI 版共用；API 推論與訓練也共用，確保算法一致）。

只用風機運轉中的資料列。刻意不放外氣、回風等「絕對溫度水準」當特徵，
避免模型用季節（例如正常資料剛好多在冬春）當捷徑，只看物理關係：
  - 外氣風門有沒有動、停在哪裡
  - 混合空氣溫度是否符合風門開度（外氣比例）
  - 送風與混合空氣溫度的差（感測器偏移）
  - 外氣條件適合省能（外氣比回風冷）時，風門有沒有打開（Economizer 設定）
  - 外氣溫度相對 Economizer 切換點時，風門開關是否合理（切換點由 train 正常資料估計）
"""

import math

import numpy as np

FEATURE_VERSION = "features-v2"

FEATURE_NAMES = [
    "damper_mean_pct",
    "damper_std_pct",
    "damper_range_pct",
    "damper_is_constant",
    "damper_at_min_position",
    "oa_minus_ra_c",
    "oa_fraction_measured",
    "oa_fraction_residual",
    "mixed_air_model_residual_c",
    "supply_minus_mixed_c",
    "supply_minus_mixed_no_cooling_c",
    "supply_minus_mixed_p10_c",
    "supply_minus_mixed_p90_c",
    "supply_air_std_c",
    "cooling_ratio",
    "economizer_favorable_ratio",
    "damper_when_favorable_pct",
    "damper_when_unfavorable_pct",
    "damper_mixed_air_corr",
    "econ_should_open_ratio",
    "econ_should_close_ratio",
    "damper_min_when_should_open",
    "damper_open_when_should_close",
]

FEATURE_NAMES_ZH = {
    "damper_mean_pct": "外氣風門平均開度",
    "damper_std_pct": "外氣風門開度變化量",
    "damper_range_pct": "外氣風門開度範圍",
    "damper_is_constant": "外氣風門整段時間完全不動",
    "damper_at_min_position": "外氣風門停在最小開度（10%）",
    "oa_minus_ra_c": "外氣與回風溫差",
    "oa_fraction_measured": "由溫度推算的外氣比例",
    "oa_fraction_residual": "推算外氣比例與風門開度的落差",
    "mixed_air_model_residual_c": "混合空氣溫度與風門開度預期值的落差",
    "supply_minus_mixed_c": "送風與混合空氣溫差",
    "supply_minus_mixed_no_cooling_c": "未冷卻時送風與混合空氣溫差",
    "supply_minus_mixed_p10_c": "送風與混合空氣溫差（低點）",
    "supply_minus_mixed_p90_c": "送風與混合空氣溫差（高點）",
    "supply_air_std_c": "送風溫度變化量",
    "cooling_ratio": "壓縮機運轉比例",
    "economizer_favorable_ratio": "外氣比回風冷的時間比例",
    "damper_when_favorable_pct": "外氣較冷時的風門平均開度",
    "damper_when_unfavorable_pct": "外氣較熱時的風門平均開度",
    "damper_mixed_air_corr": "風門開度與混合空氣溫度的連動",
    "econ_should_open_ratio": "外氣低於 Economizer 切換點的時間比例",
    "econ_should_close_ratio": "外氣高於 Economizer 切換點的時間比例",
    "damper_min_when_should_open": "外氣低於切換點時風門仍停在最小開度的比例",
    "damper_open_when_should_close": "外氣高於切換點時風門仍打開的比例",
}

# 算的時候要用 cooling_call。整段沒有冷卻資料時它們只是預設值（等於常數補值），不能當真值用或顯示（REPORT 第 8 節）
COOLING_DEPENDENT_FEATURES = ("supply_minus_mixed_no_cooling_c", "cooling_ratio")

# 這些特徵在「該情況沒發生」時填 -1（例如整段時間外氣都不比回風冷），顯示時要寫「不適用」
NOT_APPLICABLE_VALUE = -1.0
SENTINEL_FEATURES = {
    "oa_fraction_measured",
    "damper_when_favorable_pct",
    "damper_when_unfavorable_pct",
    "damper_min_when_should_open",
    "damper_open_when_should_close",
}

MIN_POSITION_PCT = 10.0      # 正常運轉的最小外氣開度；LBNL 說明文件 E1.2：OA 風門最小開度永遠 10%（資料也一致）
OA_RA_MIN_DELTA_C = 1.5      # 外氣與回風溫差太小時無法推算外氣比例
FAVORABLE_DELTA_C = 1.0      # 外氣比回風冷超過此值，視為適合引外氣
# 正常運轉時 Economizer 開風門的外氣溫度切換點：當初由 train 的兩個正常檔估計
# （外氣 9–10°C 區間風門打開比例由 88% 降到 21%，11°C 以上為 0%），只用 train 決定。
# 10/6 核對：LBNL 說明文件 E1.2 寫明這台 RTU 的設定值預設 50°F＝10°C（且混合空氣 > 45°F 才啟用），與估計一致。
ECONOMIZER_CHANGEOVER_C = 10.0
CHANGEOVER_MARGIN_C = 1.5


class NotEnoughOperation(ValueError):
    """風機運轉的資料列太少，無法判斷。"""


def _array(series: dict[str, list[float | None]], name: str) -> np.ndarray:
    return np.array([np.nan if v is None else v for v in series[name]], dtype=float)


def _nanmean(values: np.ndarray, default: float) -> float:
    values = values[~np.isnan(values)]
    return float(values.mean()) if values.size else default


def compute_features(series: dict[str, list[float | None]], min_rows: int = 30) -> dict[str, float]:
    oat = _array(series, "outdoor_air_temp_c")
    rat = _array(series, "return_air_temp_c")
    mat = _array(series, "mixed_air_temp_c")
    sat = _array(series, "supply_air_temp_c")
    dmp = _array(series, "oa_damper_command_pct")
    fan = _array(series, "fan_status")
    cool = _array(series, "cooling_call")

    keep = (fan == 1) & ~np.isnan(oat) & ~np.isnan(rat) & ~np.isnan(mat) & ~np.isnan(sat) & ~np.isnan(dmp)
    if keep.sum() < min_rows:
        raise NotEnoughOperation(f"風機運轉且資料完整的只有 {int(keep.sum())} 筆")
    oat, rat, mat, sat, dmp, cool = oat[keep], rat[keep], mat[keep], sat[keep], dmp[keep], cool[keep]

    delta = oat - rat
    frac = dmp / 100.0
    usable = np.abs(delta) >= OA_RA_MIN_DELTA_C
    measured = np.full_like(delta, np.nan)
    measured[usable] = np.clip((mat[usable] - rat[usable]) / delta[usable], -0.5, 1.5)
    s_m = sat - mat
    no_cool = cool == 0
    favorable = delta <= -FAVORABLE_DELTA_C
    unfavorable = delta >= FAVORABLE_DELTA_C

    should_open = oat <= ECONOMIZER_CHANGEOVER_C - CHANGEOVER_MARGIN_C
    should_close = oat >= ECONOMIZER_CHANGEOVER_C + CHANGEOVER_MARGIN_C
    damper_open = dmp > MIN_POSITION_PCT + 0.5

    if np.std(dmp) > 0 and np.std(mat) > 0:
        corr = float(np.corrcoef(dmp, mat)[0, 1])
    else:
        corr = 0.0

    features = {
        "damper_mean_pct": float(dmp.mean()),
        "damper_std_pct": float(dmp.std()),
        "damper_range_pct": float(dmp.max() - dmp.min()),
        "damper_is_constant": float(dmp.max() - dmp.min() < 1e-6),
        "damper_at_min_position": float(np.mean(np.abs(dmp - MIN_POSITION_PCT) < 0.5)),
        "oa_minus_ra_c": float(delta.mean()),
        "oa_fraction_measured": _nanmean(measured, default=-1.0),
        "oa_fraction_residual": _nanmean(measured - frac, default=0.0),
        "mixed_air_model_residual_c": float(np.mean(mat - (frac * oat + (1 - frac) * rat))),
        "supply_minus_mixed_c": float(np.median(s_m)),
        "supply_minus_mixed_no_cooling_c": float(np.median(s_m[no_cool])) if no_cool.any() else float(np.median(s_m)),
        "supply_minus_mixed_p10_c": float(np.percentile(s_m, 10)),
        "supply_minus_mixed_p90_c": float(np.percentile(s_m, 90)),
        "supply_air_std_c": float(sat.std()),
        "cooling_ratio": _nanmean(cool, default=0.0),   # cooling_call 允許少量缺值，不能讓一筆缺值變成 NaN
        "economizer_favorable_ratio": float(favorable.mean()),
        "damper_when_favorable_pct": float(dmp[favorable].mean()) if favorable.any() else -1.0,
        "damper_when_unfavorable_pct": float(dmp[unfavorable].mean()) if unfavorable.any() else -1.0,
        "damper_mixed_air_corr": 0.0 if math.isnan(corr) else corr,
        "econ_should_open_ratio": float(should_open.mean()),
        "econ_should_close_ratio": float(should_close.mean()),
        "damper_min_when_should_open": float((~damper_open[should_open]).mean()) if should_open.any() else -1.0,
        "damper_open_when_should_close": float(damper_open[should_close].mean()) if should_close.any() else -1.0,
    }
    return features


def to_vector(features: dict[str, float]) -> np.ndarray:
    return np.array([features[name] for name in FEATURE_NAMES], dtype=np.float32)
