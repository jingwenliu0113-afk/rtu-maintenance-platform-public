"""
M3 分析流程（docs/03 第 4.2、9 節）：

  1. 資料品質檢查 → 不合格：unknown，說明原因（失敗類型 1）
  2. 風機沒運轉／運轉資料不足 → unknown
  3. 正式判斷用規則版（locked test 後依 REPORT 6.1 第 5 條切換：test 上規則版 macro-F1 0.423 高於 AI 0.365）
       method=rule_based，信心是 null（規則版沒有機率，不虛構）
       規則版無法使用 → 正式判斷停止，回 unknown；AI 對照仍附上，只供參考
  4. AI（Random Forest＋校準）每次照算，當第二意見放在 ai_comparison：四類機率、前兩名、判斷依據
       模型檔不存在、損毀或 scikit-learn 版本不符 → 沒有 AI 對照，method=fallback_rule_based（失敗類型 3）
       規則版也無法使用 → unknown，停止自動判斷
  5. 兩個方法判斷不一樣，或 AI 沒把握（低於拒答門檻、類別接近、看不出來）→ low_confidence 與 needs_human_review
     都是 true，原因寫進 warnings（M5 與整合頁看 low_confidence 加警告）
  6. 規則版判「正常／Economizer 設定異常」但兩者在這段時間物理上無法區分 → unknown（兩個方法都適用）
  7. 整段沒有冷卻資料、其餘品質都合格 → 降級判斷（method=rule_based_degraded）：只判 R1、R3，R2 未檢查，
     都沒中回 unknown（不判正常）；不跑 AI、不用常數補值；一律低信心、需要人工確認。
     這是看過 test 之後才加的，沒有經過正式測試（REPORT 第 8 節）。有冷卻資料時不會走到這裡

「規則版＋AI 第二意見」的顯示與人工確認方式是看過 test 之後才決定的，效果不能再用 test 評估（REPORT 第 6 節）。
每一次 fallback、拒答或第二意見不一致都寫 audit log，不會靜默切換。
"""

import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np

from app.common.schemas import SuccessEnvelope
from app.modules.fault_analysis import baseline, store
from app.modules.fault_analysis.domain import KNOWN_LABELS, LABEL_NAMES_ZH, MODULE, UNKNOWN
from app.modules.fault_analysis.features import (
    COOLING_DEPENDENT_FEATURES,
    FEATURE_NAMES,
    FEATURE_NAMES_ZH,
    FEATURE_VERSION,
    NOT_APPLICABLE_VALUE,
    SENTINEL_FEATURES,
    NotEnoughOperation,
    compute_features,
    to_vector,
)
from app.modules.fault_analysis.model import MODEL_PATH, ModelUnavailable, forest_contributions, load_model
from app.modules.fault_analysis.quality import QUALITY_RULES, check_quality, degrade_for_missing_cooling

NON_CAUSAL_NOTE = "以下為模型判斷依據，不是故障的因果證明"
MIN_EVIDENCE = 3
# 判斷依據解釋的是「校準前」的 Random Forest（組長 10/5 審查 PR #27：要標示清楚，避免誤解）
MODEL_EXPLANATION_LIMITS = [
    "特徵貢獻是對校準前 Random Forest 的機率計算（bias＋各項貢獻＝校準前機率，可驗證），不是對畫面上校準後的機率；",
    "校準（isotonic）會改變機率大小，也可能改變排第一的類別，所以貢獻加總不等於校準後的信心；",
    "這些只是模型怎麼算出這個機率，不是故障的因果證明。",
]

DEGRADED_METHOD = "rule_based_degraded"
DEGRADED_WARNING = ("整段沒有冷卻資料，改用降級判斷：只判 R1（外氣風門卡住）、R3（Economizer 設定異常），"
                    "R2（送風溫度感測器偏移）未檢查，也沒有 AI 對照。原本 R2 排在 R3 前面，所以 R3 的結果無法排除感測器偏移。"
                    "降級判斷是看過正式測試後才加的，沒有經過正式測試；R1 的最小開度寫死 10%，換一棟大樓可能誤判。請人工確認。")
DEGRADED_NOTHING_FOUND = ("整段沒有冷卻資料，R1、R3 都沒有成立，但 R2（送風溫度感測器偏移）未檢查，"
                          "不能判定為正常，請人工確認")


def unobservable_reason(features: dict[str, float], label: str) -> str | None:
    """
    物理上無法判斷時直接拒答（規則在看 validation 結果之前就先定好，不調參）：
    Economizer 設定偏移只在外氣接近切換點時才會表現。整段時間外氣都高於「切換點＋餘裕」、
    風門也從沒異常打開時，正常與 Economizer 設定異常在資料上完全相同，
    此時不論模型傾向哪一個都不能下結論。
    """
    if label not in ("normal", "incorrect_economizer_setpoint"):
        return None
    if features["econ_should_open_ratio"] == 0 and features["damper_open_when_should_close"] == 0:
        return ("這段時間外氣都高於 Economizer 切換點、風門也沒有異常打開，"
                "無法區分「正常」與「Economizer 設定異常」，需換外氣較冷的時段或人工確認")
    return None


def model_path() -> Path:
    """
    展示「模型不可用」時，可用環境變數 M3_MODEL_PATH 指向不存在的檔案。
    空值（照 .env.example 複製、沒填）當作沒設定，用 repo 裡的模型；不然會被當成「模型不見」而默默改用規則版。
    """
    return Path(os.environ.get("M3_MODEL_PATH") or MODEL_PATH)


def rules_path() -> Path:
    """同上，M3_RULES_PATH 可指定規則門檻檔（測試「規則版也壞掉」用）；空值當作沒設定。"""
    return Path(os.environ.get("M3_RULES_PATH") or baseline.RULES_PATH)


def _round_features(features: dict[str, float]) -> dict[str, float]:
    return {name: round(float(value), 4) for name, value in features.items()}


def _model_evidence(fault_analysis_id: str, features: dict[str, float], contributions: np.ndarray,
                    class_index: int, label: str) -> list[dict[str, Any]]:
    """先列最多 3 項支持此判斷的特徵，再列最多 2 項反對的（反對的也要揭露），合計至少 3 項。"""
    column = contributions[:, class_index]
    supporting = [i for i in np.argsort(-column) if column[i] > 0]
    opposing = [i for i in np.argsort(column) if column[i] < 0]
    chosen = supporting[:3] + opposing[:2]
    if len(chosen) < MIN_EVIDENCE:
        rest = [i for i in np.argsort(-np.abs(column)) if i not in chosen]
        chosen += rest[:MIN_EVIDENCE - len(chosen)]
    items = []
    for index in chosen:
        name = FEATURE_NAMES[index]
        value = column[index]
        supports = value >= 0
        raw = features[name]
        shown = "不適用（這段時間沒有此情況）" if name in SENTINEL_FEATURES and raw == NOT_APPLICABLE_VALUE else f"{raw:.2f}"
        items.append({
            "type": "model_feature",
            "id": f"{fault_analysis_id}:{name}",
            "source": "ai_comparison",
            "feature": name,
            "feature_name_zh": FEATURE_NAMES_ZH[name],
            "value": round(float(features[name]), 4),
            "direction": "supports" if supports else "opposes",
            "importance": round(float(abs(value)), 4),
            "contribution": round(float(value), 4),
            "summary": (f"{FEATURE_NAMES_ZH[name]} = {shown}，"
                        f"使校準前的模型{'更傾向' if supports else '較不傾向'}判斷為「{LABEL_NAMES_ZH[label]}」"),
        })
    return items


def _model_explanation(forest_classes: list[str], bias: np.ndarray, contributions: np.ndarray, class_index: int,
                       label: str, calibrated_probability: float) -> dict[str, Any]:
    """判斷依據解釋的是哪個模型、哪個類別，以及校準前後的機率與類別是否一致（讓使用者知道依據和信心數字的關係）。"""
    uncalibrated = bias + contributions.sum(axis=0)
    top_label = str(forest_classes[int(np.argmax(uncalibrated))])
    return {
        "method": "tree_path_contributions",
        "explains": "uncalibrated_random_forest",
        "explained_label": label,
        "bias": round(float(bias[class_index]), 4),
        "uncalibrated_probability": round(float(uncalibrated[class_index]), 4),
        "calibrated_probability": round(calibrated_probability, 4),
        "uncalibrated_top_label": top_label,
        "same_class_before_and_after_calibration": top_label == label,
        "limitations": MODEL_EXPLANATION_LIMITS,
    }


def _rule_evidence(fault_analysis_id: str, result: baseline.BaselineResult) -> list[dict[str, Any]]:
    return [
        {"type": "model_feature", "id": f"{fault_analysis_id}:rule:{item['feature']}", "source": "rule_baseline",
         "rule_version": result.version, **item}
        for item in result.evidence
    ]


def analyze(case_id: str, telemetry_dataset_id: str, telemetry_window_id: str,
            observations: list[dict[str, Any]], source_evidence_ids: list[str]) -> dict[str, Any]:
    started = time.perf_counter()
    fault_analysis_id = str(uuid4())
    report = degrade_for_missing_cooling(check_quality(observations))
    record: dict[str, Any] = {
        "fault_analysis_id": fault_analysis_id,
        "case_id": case_id,
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
        "telemetry_dataset_id": telemetry_dataset_id,
        "telemetry_window_id": telemetry_window_id,
        "source_evidence_ids": list(source_evidence_ids),
        "data_quality": report.to_data(),
        "feature_version": FEATURE_VERSION,
        "class_probabilities": None,
        "confidence": None,
        "features": None,
        "baseline": None,
        "abstention_reason": None,
        "warnings": [],
        "evidence": [],
        "explanation": None,   # 正式判斷（規則版）的依據說明
        "ai_comparison": None,  # AI 第二意見：四類機率、前兩名、判斷依據（模型不能用時是 None）
        # 判斷過程（拒答、fallback、規則版不可用…），建立分析時整份寫進共用稽核紀錄，不會靜默切換
        "decision_trail": [],
        "fallback_used": False,
        # 原始輸入一併保存：頁面可以重畫時序圖，也能追溯判斷依據（不放進 API 回應，避免太大）
        "observations": observations,
    }
    window_evidence = {"type": "sensor_window", "id": f"{telemetry_dataset_id}:{telemetry_window_id}"}
    if report.timestamps:
        window_evidence["locator"] = f"{report.timestamps[0].isoformat()}/{report.timestamps[-1].isoformat()}"

    def abstain(reason: str, method: str, model_version: str) -> None:
        record.update(label=UNKNOWN, low_confidence=True, abstention_reason=reason, method=method,
                      model_version=model_version, status="needs_review", needs_human_review=True)
        record["warnings"].append(reason)
        record["decision_trail"].append({"event": "abstained", "method": method, "reason": reason})

    if not report.passed:
        reasons = "；".join(i["message"] for i in report.issues if i["severity"] == "fail")
        abstain(f"資料品質不合格：{reasons}", "none", QUALITY_RULES["version"])
    else:
        try:
            features = compute_features(report.series, min_rows=QUALITY_RULES["min_rows"])
        except NotEnoughOperation as exc:
            abstain(f"RTU 風機未運轉或運轉資料不足，無法判斷（{exc}）", "none", QUALITY_RULES["version"])
            features = None
        if features is not None and report.cooling_unavailable:
            _judge_without_cooling(record, features, abstain)
        elif features is not None:
            record["features"] = _round_features(features)
            try:
                rule_result = baseline.classify(features, baseline.load_rules(rules_path()))
                record["baseline"] = {"label": rule_result.label, "rule": rule_result.rule, "version": rule_result.version}
            except baseline.RulesUnavailable as exc:
                rule_result = None
                record["warnings"].append(f"規則版無法使用（{exc}）")
                record["decision_trail"].append({"event": "baseline_unavailable", "reason": str(exc)})
            _predict(record, features, rule_result, abstain)

    record["model_label"] = record["label"]   # 模型原判；之後的人工覆核不會改這個欄位
    record["evidence"].append(window_evidence)
    record["processing_ms"] = int((time.perf_counter() - started) * 1000)
    return record


NO_TELEMETRY_PREFIX = "找不到感測資料："
DEMO_WARNING = "這段資料是展示用的模擬資料，不是真實設備的量測，結果不能當準確度"


def analyze_from_telemetry(case_id: str, window) -> dict[str, Any]:
    """
    主管在案件上按按鈕：把找到的資料（telemetry.TelemetryWindow）交給 analyze，判斷流程完全一樣。
    找不到資料時留下 unknown 紀錄並寫明原因，回傳的紀錄照樣存進 fault_analyses，報修流程不中斷。
    """
    record = analyze(case_id, window.telemetry_dataset_id, window.telemetry_window_id, window.observations, [])
    if window.problem:
        reason = NO_TELEMETRY_PREFIX + window.problem
        record.update(abstention_reason=reason, warnings=[reason], evidence=[],
                      decision_trail=[{"event": "abstained", "method": "none", "reason": reason}])
    record["warnings"].extend(window.notes)
    if window.is_demo:
        record["warnings"].append(DEMO_WARNING)
    record["telemetry_source"] = {
        "site_code": window.site_code,
        "asset_id": window.asset_id,
        "window_start": window.start.isoformat() if window.start else None,
        "window_end": window.end.isoformat() if window.end else None,
        "is_demo": window.is_demo,
    }
    return record


AI_COMPARISON_NOTE = ("AI 對照（第二意見）：正式判斷是規則版。locked test 上 AI macro-F1 0.365、規則版 0.423（REPORT 6.2），"
                      "兩者都未達契約門檻 0.70；依 REPORT 6.1 第 5 條改用規則版；AI 的機率與依據只供主管參考，信心不是正式判斷的信心。")


def _ai_opinion(fault_analysis_id: str, features: dict[str, float], bundle) -> dict[str, Any]:
    """AI 照原本的方式算（模型、校準、拒答門檻都不變），結果只當第二意見。"""
    vector = to_vector(features).reshape(1, -1)
    proba = bundle.calibrator.predict_proba(vector)[0]
    probabilities = {str(c): round(float(p), 4) for c, p in zip(bundle.classes, proba)}
    order = np.argsort(-proba)
    top, second = int(order[0]), int(order[1])
    top_label, second_label = str(bundle.classes[top]), str(bundle.classes[second])
    bias, contributions = forest_contributions(bundle.forest, vector[0])
    forest_classes = [str(c) for c in bundle.forest.classes_]
    forest_index = forest_classes.index(top_label)
    reason, kind = None, None
    if proba[top] < bundle.confidence_threshold or float(proba[top] - proba[second]) < bundle.margin_threshold:
        reason, kind = (f"信心不足或類別接近：最高為「{LABEL_NAMES_ZH[top_label]}」{proba[top]:.0%}、"
                        f"其次「{LABEL_NAMES_ZH[second_label]}」{proba[second]:.0%}，未達門檻 {bundle.confidence_threshold:.0%}"), "low_confidence"
    elif unobservable_reason(features, top_label):
        reason, kind = unobservable_reason(features, top_label), "unobservable"
    return {
        "note": AI_COMPARISON_NOTE,
        "model_version": bundle.version,
        "label": top_label,
        "confidence": round(float(proba[top]), 4),
        "class_probabilities": {label: probabilities.get(label, 0.0) for label in KNOWN_LABELS},
        "top2": [{"label": top_label, "probability": round(float(proba[top]), 4)},
                 {"label": second_label, "probability": round(float(proba[second]), 4)}],
        "abstained": reason is not None,
        "abstention_kind": kind,
        "abstention_reason": reason,
        "evidence": _model_evidence(fault_analysis_id, features, contributions, forest_index, top_label),
        "explanation": _model_explanation(forest_classes, bias, contributions, forest_index, top_label, float(proba[top])),
    }


def _rule_explanation(rule_result: baseline.BaselineResult) -> dict[str, Any]:
    return {"method": "rule_thresholds", "explains": "rule_baseline", "explained_label": rule_result.label,
            "rule_version": rule_result.version,
            "limitations": ["依據是規則實際比對的特徵與門檻，直接對應規則版的判斷；規則版沒有機率，不顯示信心。"]}


def _second_opinion_concern(rule_label: str, ai: dict[str, Any] | None) -> str | None:
    """兩個方法判斷不一樣，或 AI 沒把握時，回傳要寫進 warnings 的原因；一致而且 AI 有把握時回 None。"""
    if ai is None:
        return None
    rule_zh, ai_zh = LABEL_NAMES_ZH[rule_label], LABEL_NAMES_ZH[ai["label"]]
    if ai["abstention_kind"] == "low_confidence":
        return f"規則版判{rule_zh}，AI 沒把握（{ai['confidence']:.2f}），請人工確認"
    if ai["abstention_kind"] == "unobservable":
        return f"規則版判{rule_zh}，AI 認為這段時間看不出來（AI 最傾向{ai_zh} {ai['confidence']:.2f}），請人工確認"
    if ai["label"] != rule_label:
        return f"規則版判{rule_zh}，AI 判{ai_zh}（{ai['confidence']:.2f}），兩者不同，請人工確認"
    return None


def _predict(record: dict[str, Any], features: dict[str, float], rule_result: baseline.BaselineResult | None,
             abstain) -> None:
    fault_analysis_id = record["fault_analysis_id"]
    try:
        bundle = load_model(model_path())
        if bundle.feature_names != FEATURE_NAMES:
            raise ModelUnavailable("模型的特徵版本與程式不符")
        model_error = None
    except ModelUnavailable as exc:
        bundle, model_error = None, str(exc)
    ai = _ai_opinion(fault_analysis_id, features, bundle) if bundle is not None else None
    record["ai_comparison"] = ai

    if rule_result is None:
        if ai is None:
            # 模型與規則版都不能用：停止自動判斷（docs/03 第 9 節）
            record["decision_trail"].append({"event": "automatic_judgement_stopped", "reason": model_error})
            abstain(f"AI 模型與規則版都無法使用（{model_error}），已停止自動判斷，請人工判斷", "none", "unavailable")
            return
        # 正式判斷（規則版）不能用：停止正式判斷，不讓 test 上輸給規則版的 AI 頂上；AI 對照照樣附上
        record["evidence"] = list(ai["evidence"])
        record["decision_trail"].append({"event": "formal_judgement_stopped", "reason": "規則版無法使用"})
        abstain("規則版（正式判斷）無法使用，已停止正式判斷；AI 對照只供參考，請人工判斷", "none", "unavailable")
        return

    record["evidence"] = _rule_evidence(fault_analysis_id, rule_result) + (list(ai["evidence"]) if ai else [])
    record["explanation"] = _rule_explanation(rule_result)
    if ai is None:
        # 失敗類型 3：沒有 AI 對照，只剩規則版；畫面標示 fallback_rule_based，並寫 audit
        method = "fallback_rule_based"
        record["fallback_used"] = True
        record["warnings"].append(f"AI 對照無法使用（{model_error}），只有規則版 {rule_result.version} 的判斷、"
                                  "沒有第二意見，請人工確認")
        record["decision_trail"].append({"event": "model_fallback", "reason": model_error,
                                         "fallback_version": rule_result.version})
    else:
        method = "rule_based"

    reason = unobservable_reason(features, rule_result.label)
    if reason:
        abstain(reason, method, rule_result.version)
        return
    concern = _second_opinion_concern(rule_result.label, ai)
    if concern:
        record["warnings"].append(concern)
        record["decision_trail"].append({"event": "second_opinion_flag", "reason": concern})
    flagged = ai is None or concern is not None
    record.update(label=rule_result.label, low_confidence=flagged, method=method, model_version=rule_result.version,
                  status="partial" if flagged else "success", needs_human_review=flagged)


def _judge_without_cooling(record: dict[str, Any], features: dict[str, float], abstain) -> None:
    """
    降級判斷（模組開頭第 7 點）。門檻、R1、R3 都跟原本相同；需要 cooling_call 的特徵不傳進規則，也不顯示預設值。
    不呼叫 load_model：隨機森林的特徵裡有冷卻資料，缺了就只能補常數。
    """
    usable = {name: value for name, value in features.items() if name not in COOLING_DEPENDENT_FEATURES}
    record["features"] = {**_round_features(usable), **dict.fromkeys(COOLING_DEPENDENT_FEATURES)}
    try:
        rule_result = baseline.classify_without_cooling(usable, baseline.load_rules(rules_path()))
    except baseline.RulesUnavailable as exc:
        record["warnings"].append(f"規則版無法使用（{exc}）")
        record["decision_trail"].append({"event": "baseline_unavailable", "reason": str(exc)})
        abstain("整段沒有冷卻資料，規則版也無法使用，已停止自動判斷，請人工判斷", "none", "unavailable")
        return

    checked = list(baseline.RULES_CHECKED_WITHOUT_COOLING)
    not_checked = list(baseline.RULES_NOT_CHECKED_WITHOUT_COOLING)
    record["baseline"] = {"label": rule_result.label, "rule": rule_result.rule, "version": rule_result.version,
                          "rules_checked": checked, "rules_not_checked": not_checked}
    record["evidence"] = _rule_evidence(record["fault_analysis_id"], rule_result)
    record["explanation"] = _rule_explanation(rule_result)
    record["fallback_used"] = True
    record["warnings"].append(DEGRADED_WARNING)
    record["decision_trail"].append({"event": "degraded_no_cooling", "reason": "整段沒有冷卻資料",
                                     "rules_checked": checked, "rules_not_checked": not_checked})

    reason = DEGRADED_NOTHING_FOUND if rule_result.label == UNKNOWN else unobservable_reason(features, rule_result.label)
    if reason:
        abstain(reason, DEGRADED_METHOD, rule_result.version)
        return
    record.update(label=rule_result.label, low_confidence=True, method=DEGRADED_METHOD,
                  model_version=rule_result.version, status="partial", needs_human_review=True)


def _timeline_item(event: dict[str, Any]) -> dict[str, Any]:
    """稽核事件給畫面看的摘要（完整紀錄在 audit_logs；這裡不放 before／after 與雜湊）。"""
    keys = ("action", "actor_id", "role", "timestamp", "model_version", "fallback_used", "label", "method",
            "review_label", "model_label", "review_note", "attempted_action", "reason", "decision_trail")
    return {key: event[key] for key in keys if key in event}


def to_envelope(record: dict[str, Any], events: list[dict[str, Any]]) -> SuccessEnvelope:
    """events：這筆分析的稽核事件（store.audit_events）；覆核紀錄從裡面取出。"""
    reviews = store.reviews_from_events(events)
    data_keys = ("fault_analysis_id", "analyzed_at", "telemetry_dataset_id", "telemetry_window_id", "source_evidence_ids",
                 "label", "model_label", "low_confidence", "abstention_reason", "method", "data_quality",
                 "class_probabilities", "baseline", "features", "feature_version", "decision_trail")
    data = {key: record[key] for key in data_keys}
    data["explanation_note"] = NON_CAUSAL_NOTE
    data["explanation"] = record.get("explanation")   # 這個欄位加入前存的分析沒有，回 None
    data["ai_comparison"] = record.get("ai_comparison")   # 10/7 切換前存的分析沒有，回 None
    data["reviews"] = reviews
    # 這筆分析的稽核時間軸（建立、拒答、fallback、覆核），頁面直接顯示（docs/03 第 7、9 節）
    data["audit_events"] = [_timeline_item(event) for event in events]
    data["latest_review_label"] = reviews[-1]["review_label"] if reviews else None
    if "telemetry_source" in record:   # 只有從 telemetry_readings 分析的才有；原本的分析回應不變
        data["telemetry_source"] = record["telemetry_source"]
    return SuccessEnvelope(
        case_id=record["case_id"],
        module=MODULE,
        status=record["status"],
        data=data,
        confidence=record["confidence"],
        evidence=record["evidence"],
        needs_human_review=record["needs_human_review"],
        warnings=record["warnings"],
        model_version=record["model_version"],
        processing_ms=record["processing_ms"],
    )
