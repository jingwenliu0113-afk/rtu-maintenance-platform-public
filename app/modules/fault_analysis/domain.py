"""
M3 共用常數：標籤、canonical 感測欄位（docs/03 第 3、4.2 節）。

其他模組只能依賴這裡的 canonical 欄名；LBNL 原始欄名只出現在 pipeline/adapter.py。
"""

from typing import Literal

MODULE = "rtu_fault_analysis"

# 訓練與標準測試的四類 ground truth
KNOWN_LABELS = (
    "normal",
    "oa_damper_stuck",
    "incorrect_economizer_setpoint",
    "supply_air_temperature_sensor_bias",
)
# unknown 是推論階段的拒答結果，不是第五個故障類別
UNKNOWN = "unknown"

FaultLabel = Literal[
    "normal",
    "oa_damper_stuck",
    "incorrect_economizer_setpoint",
    "supply_air_temperature_sensor_bias",
    "unknown",
]

LABEL_NAMES_ZH = {
    "normal": "正常",
    "oa_damper_stuck": "外氣風門卡住",
    "incorrect_economizer_setpoint": "Economizer／控制設定異常",
    "supply_air_temperature_sensor_bias": "送風溫度感測器偏移",
    "unknown": "無法判定",
}

# canonical 感測欄位：溫度一律攝氏、百分比 0–100、狀態 0/1
TEMPERATURE_FIELDS = (
    "outdoor_air_temp_c",
    "return_air_temp_c",
    "mixed_air_temp_c",
    "supply_air_temp_c",
)
PERCENT_FIELDS = ("oa_damper_command_pct",)
STATUS_FIELDS = ("fan_status", "cooling_call", "economizer_enabled")
NUMERIC_FIELDS = TEMPERATURE_FIELDS + PERCENT_FIELDS + STATUS_FIELDS
# LBNL 實驗資料沒有 Economizer 啟用訊號，無法安全映射，所以列為選填：
# 有給就檢查格式，沒給只提出警告，不會用常數補值（docs/03 第 4.2 節）。
OPTIONAL_FIELDS = ("economizer_enabled",)
REQUIRED_NUMERIC_FIELDS = tuple(f for f in NUMERIC_FIELDS if f not in OPTIONAL_FIELDS)

FIELD_NAMES_ZH = {
    "outdoor_air_temp_c": "外氣溫度",
    "return_air_temp_c": "回風溫度",
    "mixed_air_temp_c": "混合空氣溫度",
    "supply_air_temp_c": "送風溫度",
    "oa_damper_command_pct": "外氣風門命令",
    "fan_status": "風機狀態",
    "cooling_call": "冷卻需求",
    "economizer_enabled": "Economizer 啟用",
}
