"""
非 AI baseline：依物理直覺的門檻規則（docs/03 第 6 節）。

規則依序判斷，第一個成立的就是結果：
  R1 外氣風門整段時間完全不動，且不是停在最小開度（10%）         → oa_damper_stuck
  R2 未冷卻時送風與混合空氣溫差偏離正常範圍                        → supply_air_temperature_sensor_bias
  R3 外氣夠冷（適合引外氣）的時間很多，風門卻幾乎都停在最小開度      → incorrect_economizer_setpoint
  其餘                                                            → normal

門檻存在 artifacts/baseline_rules.json（帶版本號），只用 train 決定
（pipeline/fit_baseline.py），不看 test。模型不可用時，這也是 fallback 的判斷方法。

整段沒有冷卻資料時改用 classify_without_cooling：同樣的 R1、R3 與門檻，R2 未檢查，都沒中回 unknown（不判正常）。
這是看過 test 之後才加的降級判斷，沒有經過正式測試（REPORT 第 8 節）。
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.modules.fault_analysis.domain import UNKNOWN
from app.modules.fault_analysis.features import FEATURE_NAMES_ZH, MIN_POSITION_PCT

RULES_PATH = Path(__file__).resolve().parent / "artifacts" / "baseline_rules.json"

REQUIRED_KEYS = ("version", "bias_low_c", "bias_high_c", "economizer_favorable_min_ratio",
                 "economizer_min_position_ratio")

RULES_CHECKED_WITHOUT_COOLING = ("R1", "R3")
RULES_NOT_CHECKED_WITHOUT_COOLING = ("R2",)


class RulesUnavailable(Exception):
    """門檻檔不存在或損毀。不可以默默改用未驗證的預設值（docs/03 第 9 節）。"""


@dataclass
class BaselineResult:
    label: str
    rule: str
    version: str
    evidence: list[dict[str, Any]]


def load_rules(path: Path = RULES_PATH) -> dict[str, Any]:
    try:
        rules = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RulesUnavailable("規則門檻檔不存在或無法讀取") from exc
    if not isinstance(rules, dict) or any(key not in rules for key in REQUIRED_KEYS):
        raise RulesUnavailable("規則門檻檔內容不完整")
    return rules


def _evidence(feature: str, value: float, supports: bool, summary: str, weight: float) -> dict[str, Any]:
    return {
        "feature": feature,
        "feature_name_zh": FEATURE_NAMES_ZH[feature],
        "value": round(float(value), 3),
        "direction": "supports" if supports else "opposes",
        "importance": weight,
        "summary": summary,
    }


def _rule_r1(features: dict[str, float]) -> tuple[bool, dict[str, Any]]:
    damper_constant = features["damper_is_constant"] >= 1
    at_min = abs(features["damper_mean_pct"] - MIN_POSITION_PCT) < 0.5
    hit = damper_constant and not at_min
    return hit, _evidence("damper_is_constant", features["damper_is_constant"], hit,
                          f"風門開度{'整段不動' if damper_constant else '有變化'}，平均 {features['damper_mean_pct']:.1f}%", 1.0)


def _rule_r3(features: dict[str, float], rules: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    favorable = features["economizer_favorable_ratio"]
    min_ratio = features["damper_at_min_position"]
    hit = favorable >= rules["economizer_favorable_min_ratio"] and min_ratio >= rules["economizer_min_position_ratio"]
    return hit, _evidence("economizer_favorable_ratio", favorable, hit,
                          f"外氣比回風冷的時間 {favorable:.0%}，其中風門停在最小開度 {min_ratio:.0%}", 1.0)


def classify(features: dict[str, float], rules: dict[str, Any] | None = None) -> BaselineResult:
    rules = rules or load_rules()
    version = rules["version"]
    s_m = features["supply_minus_mixed_no_cooling_c"]
    r1_hit, r1_evidence = _rule_r1(features)
    r2_hit = s_m < rules["bias_low_c"] or s_m > rules["bias_high_c"]
    r3_hit, r3_evidence = _rule_r3(features, rules)

    checks = [
        r1_evidence,
        _evidence("supply_minus_mixed_no_cooling_c", s_m, r2_hit,
                  f"未冷卻時送風減混合空氣溫度 {s_m:.2f}°C（規則正常範圍 {rules['bias_low_c']}～{rules['bias_high_c']}°C）", 1.0),
        r3_evidence,
    ]

    if r1_hit:
        label, rule = "oa_damper_stuck", "R1"
    elif r2_hit:
        label, rule = "supply_air_temperature_sensor_bias", "R2"
    elif r3_hit:
        label, rule = "incorrect_economizer_setpoint", "R3"
    else:
        label, rule = "normal", "none"
    return BaselineResult(label, rule, version, checks)


def classify_without_cooling(features: dict[str, float], rules: dict[str, Any] | None = None) -> BaselineResult:
    """
    降級判斷：整段沒有冷卻資料時只判 R1、R3。R2 要看「未冷卻時」的溫差，沒有冷卻資料就不知道哪些分鐘沒在冷卻。
    都沒中時回 unknown：R2 沒檢查，不能說是正常。
    """
    rules = rules or load_rules()
    r1_hit, r1_evidence = _rule_r1(features)
    r3_hit, r3_evidence = _rule_r3(features, rules)
    if r1_hit:
        label, rule = "oa_damper_stuck", "R1"
    elif r3_hit:
        label, rule = "incorrect_economizer_setpoint", "R3"
    else:
        label, rule = UNKNOWN, "none"
    return BaselineResult(label, rule, rules["version"], [r1_evidence, r3_evidence])
