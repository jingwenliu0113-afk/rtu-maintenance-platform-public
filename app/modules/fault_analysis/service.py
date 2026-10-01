"""
M3 分析流程（docs/03 第 4.2 節）— 第 3 步：規則版

  1. 資料品質檢查 → 不合格：unknown，說明原因
  2. 風機沒運轉／運轉資料不足 → unknown
  3. 規則版（artifacts/baseline_rules.json，只用 train 決定門檻）判斷 normal 與三種故障

AI 模型在第 4 步加入。判斷過程記在 decision_trail，建立分析時一併寫進共用稽核紀錄。
"""

import time
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.common.schemas import SuccessEnvelope
from app.modules.fault_analysis import baseline, store
from app.modules.fault_analysis.domain import MODULE, UNKNOWN
from app.modules.fault_analysis.features import FEATURE_VERSION, NotEnoughOperation, compute_features
from app.modules.fault_analysis.quality import QUALITY_RULES, check_quality

NON_CAUSAL_NOTE = "以下為規則判斷依據，不是故障的因果證明"


def _round_features(features: dict[str, float]) -> dict[str, float]:
    return {name: round(float(value), 4) for name, value in features.items()}


def _rule_evidence(fault_analysis_id: str, result: baseline.BaselineResult) -> list[dict[str, Any]]:
    return [
        {"type": "model_feature", "id": f"{fault_analysis_id}:rule:{item['feature']}", "rule_version": result.version, **item}
        for item in result.evidence
    ]


def analyze(case_id: str, telemetry_dataset_id: str, telemetry_window_id: str,
            observations: list[dict[str, Any]], source_evidence_ids: list[str]) -> dict[str, Any]:
    started = time.perf_counter()
    fault_analysis_id = str(uuid4())
    report = check_quality(observations)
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
        "decision_trail": [],
        "fallback_used": False,
        # 原始輸入一併保存：之後頁面可以重畫時序圖，也能追溯判斷依據（不放進 API 回應，避免太大）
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
        if features is not None:
            record["features"] = _round_features(features)
            result = baseline.classify(features, baseline.load_rules())
            record["baseline"] = {"label": result.label, "rule": result.rule, "version": result.version}
            record["evidence"] = _rule_evidence(fault_analysis_id, result)
            record.update(label=result.label, low_confidence=False, method="rule_baseline",
                          model_version=result.version, status="success", needs_human_review=False)

    record["model_label"] = record["label"]   # 原判；之後的人工覆核不會改這個欄位
    record["evidence"].append(window_evidence)
    record["processing_ms"] = int((time.perf_counter() - started) * 1000)
    return record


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
    data["reviews"] = reviews
    # 這筆分析的稽核時間軸（建立、拒答、fallback、覆核），頁面直接顯示（docs/03 第 7、9 節）
    data["audit_events"] = [_timeline_item(event) for event in events]
    data["latest_review_label"] = reviews[-1]["review_label"] if reviews else None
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
