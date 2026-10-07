"""
M3 評估程式（docs/03 第 8 節）。

  開發時：python -m app.modules.fault_analysis.pipeline.evaluate --split validation
  正式分數（組長執行）：python -m app.modules.fault_analysis.pipeline.evaluate --split test --confirm-locked-test

⚠️ owner 開發時不要跑 test。看過 test 結果就不能再回頭調整模型、特徵、門檻或品質規則。

輸出到 app/modules/fault_analysis/reports/<split>/：metrics.json、pr_curves.svg、calibration.svg。
metrics.json 的 reference_metrics 是 10/7 跑 test 之前登記的參考指標（REPORT 6.1）：只供簡報說明，不用來選正式方法、不跟門檻比。
評估時窗一律不重疊（stride 120 分鐘），只含風機運轉中的時窗。
"""

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    confusion_matrix,
    f1_score,
    precision_recall_curve,
    precision_recall_fscore_support,
)

from app.modules.fault_analysis import baseline
from app.modules.fault_analysis.service import unobservable_reason
from app.modules.fault_analysis.domain import KNOWN_LABELS, UNKNOWN
from app.modules.fault_analysis.features import FEATURE_NAMES, FEATURE_NAMES_ZH, NotEnoughOperation, compute_features
from app.modules.fault_analysis.model import MODEL_PATH, forest_contributions, load_model
from app.modules.fault_analysis.pipeline import econ_observability, svg
from app.modules.fault_analysis.pipeline.adapter import (
    EVAL_STRIDE_MINUTES,
    RELEASE_DIR,
    iter_windows,
    load_case_file,
    manifest_rows,
    to_observations,
)
from app.modules.fault_analysis.pipeline.dataset import build_feature_table
from app.modules.fault_analysis.pipeline.train import abstain_mask
from app.modules.fault_analysis.quality import check_quality

REPORT_DIR = Path(__file__).resolve().parents[1] / "reports"
QUALITY_CASES = RELEASE_DIR / "quality_cases.jsonl"
LABELS = list(KNOWN_LABELS)
FAULT_LABELS = [label for label in LABELS if label != "normal"]


def expected_calibration_error(proba: np.ndarray, y_true: np.ndarray, classes: list[str], bins: int = 10
                               ) -> tuple[float, list[dict[str, float]]]:
    confidence = proba.max(axis=1)
    correct = np.array(classes)[proba.argmax(axis=1)] == y_true
    edges = np.linspace(0, 1, bins + 1)
    ece, table = 0.0, []
    for low, high in zip(edges[:-1], edges[1:]):
        mask = (confidence > low) & (confidence <= high)
        if not mask.any():
            continue
        gap = abs(correct[mask].mean() - confidence[mask].mean())
        ece += mask.mean() * gap
        table.append({"bin": f"{low:.1f}-{high:.1f}", "count": int(mask.sum()),
                      "mean_confidence": float(confidence[mask].mean()), "accuracy": float(correct[mask].mean())})
    return float(ece), table


def classification_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict[str, Any]:
    precision, recall, f1, support = precision_recall_fscore_support(
        y_true, y_pred, labels=LABELS, zero_division=0)
    return {
        "accuracy": float(accuracy_score(y_true, y_pred)),
        "macro_f1": float(f1_score(y_true, y_pred, labels=LABELS, average="macro", zero_division=0)),
        "per_class": {label: {"precision": float(p), "recall": float(r), "f1": float(f), "support": int(s)}
                      for label, p, r, f, s in zip(LABELS, precision, recall, f1, support)},
        "fault_recall": {label: float(recall[LABELS.index(label)]) for label in FAULT_LABELS},
        # 展示腳本要求說明誤報：正常被判成故障（誤報）、故障被判成正常（漏報）
        "false_alarms": {"normal_windows": int((y_true == "normal").sum()),
                         "called_fault": int(((y_true == "normal") & (y_pred != "normal")).sum())},
        "missed_faults": {"fault_windows": int((y_true != "normal").sum()),
                          "called_normal": int(((y_true != "normal") & (y_pred == "normal")).sum())},
        "confusion_matrix": {"labels": LABELS,
                             "matrix": confusion_matrix(y_true, y_pred, labels=LABELS).tolist()},
    }


def quality_pass_stats(split: str) -> dict[str, int]:
    """真實運轉時窗中，有多少被品質檢查誤擋（應接近 0）。"""
    total = blocked = 0
    for row in manifest_rows({split}):
        frame = load_case_file(RELEASE_DIR / row["local_path"])
        for _, piece in iter_windows(frame, EVAL_STRIDE_MINUTES):
            report = check_quality(to_observations(piece))
            total += 1
            if not report.passed:
                blocked += 1
                continue
            try:
                compute_features(report.series)
            except NotEnoughOperation:
                blocked += 1
    return {"operating_windows": total, "blocked_by_quality": blocked}


def quality_case_results() -> dict[str, Any]:
    from app.modules.fault_analysis import service   # 只做計算，不寫資料庫

    if not QUALITY_CASES.exists():
        return {"available": False}
    cases = [json.loads(line) for line in QUALITY_CASES.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = []
    for case in cases:
        record = service.analyze("00000000-0000-4000-8000-000000000000", case["telemetry_dataset_id"],
                                 case["telemetry_window_id"], case["observations"], [])
        rows.append({
            "quality_case_id": case["quality_case_id"],
            "description": case["description"],
            "label": record["label"],
            "blocked": record["label"] == UNKNOWN,
            "blocked_by_quality_gate": record["data_quality"]["status"] == "fail",
            "reason": record["abstention_reason"],
        })
    blocked = sum(r["blocked"] for r in rows)
    return {
        "available": True,
        "cases": len(rows),
        "blocked": blocked,
        "block_rate": blocked / len(rows),
        "blocked_by_quality_gate": sum(r["blocked_by_quality_gate"] for r in rows),
        "results": rows,
    }


def failure_cases(table, proba: np.ndarray, pred: np.ndarray, kept: np.ndarray, bundle, limit: int = 6
                  ) -> list[dict[str, Any]]:
    """挑出判錯的時窗（先挑「沒拒答卻判錯」，再挑拒答的），附上主要判斷依據。"""
    wrong = np.where(pred != table["label"].to_numpy())[0]
    wrong = sorted(wrong, key=lambda i: (not kept[i], -proba[i].max()))
    picked, seen_pairs = [], Counter()
    for index in wrong:
        pair = (table["label"].iloc[index], pred[index])
        if seen_pairs[pair] >= 2:
            continue
        seen_pairs[pair] += 1
        x = table[FEATURE_NAMES].to_numpy(np.float32)[index]
        bias, contributions = forest_contributions(bundle.forest, x)
        class_index = list(bundle.forest.classes_).index(pred[index])
        column = contributions[:, class_index]
        top = np.argsort(-column)[:3]
        picked.append({
            "window_id": table["window_id"].iloc[index],
            "true_label": table["label"].iloc[index],
            "predicted_label": str(pred[index]),
            "confidence": float(proba[index].max()),
            "abstained": bool(not kept[index]),
            # top_features 的貢獻是對校準前 Random Forest 的機率（不是上面校準後的 confidence）
            "contribution_basis": "uncalibrated_random_forest",
            "uncalibrated_probability": float(bias[class_index] + column.sum()),
            "top_features": [{"feature": FEATURE_NAMES[i], "feature_name_zh": FEATURE_NAMES_ZH[FEATURE_NAMES[i]],
                              "value": float(x[i]), "contribution": float(column[i])} for i in top],
        })
        if len(picked) >= limit:
            break
    return picked


# ---------------------------------------------------------------------------
# 參考指標（組長 10/7 要求，跑 test 之前登記）：簡報說明 AI 的價值用。
# 不用來選正式方法（正式比較照 REPORT 6.1）、不跟契約門檻比，也不調整任何東西。
# ---------------------------------------------------------------------------

REFERENCE_NOTE = ("參考指標（2026-10-07 跑 test 之前登記）：只供簡報說明，不用來選正式方法、不和契約門檻比、不調整任何東西；"
                  "正式比較照 REPORT 6.1。分母和主要指標相同：通過品質檢查、風機運轉中的不重疊 2 小時時窗。"
                  "排除類與不算錯類的指標，AI 用的是校準後、不拒答的輸出（跟正式 macro-F1 一樣）。")


def macro_f1_present(y_true: np.ndarray, y_pred: np.ndarray) -> float | None:
    """只對「這批時窗裡真的有出現」的類別取平均（某類被排除或沒出現時，不讓它的 0 分拉低平均）。"""
    present = [label for label in LABELS if (y_true == label).any()]
    if not present:
        return None
    return float(f1_score(y_true, y_pred, labels=present, average="macro", zero_division=0))


def subset_scores(y_true: np.ndarray, y_pred: np.ndarray) -> dict[str, Any]:
    if len(y_true) == 0:
        return {"windows": 0, "accuracy": None, "macro_f1": None, "recall": {}}
    return {
        "windows": int(len(y_true)),
        "windows_by_label": {label: int((y_true == label).sum()) for label in LABELS if (y_true == label).any()},
        "accuracy": float((y_true == y_pred).mean()),
        "macro_f1": macro_f1_present(y_true, y_pred),
        "recall": {label: float((y_pred[y_true == label] == label).mean()) for label in LABELS if (y_true == label).any()},
    }


def top2_hits(proba: np.ndarray, y_true: np.ndarray, classes: list[str]) -> dict[str, Any]:
    """真實類別是否在機率最高的兩類之內（不管有沒有拒答）。
    校準後的機率可能同分（isotonic 是階梯函數），所以分兩種算法並列：
      保守：同分不論怎麼排，真實類別都在前兩名才算命中
      寬鬆：同分時只要有可能排進前兩名就算命中"""
    index = np.array([classes.index(label) for label in y_true])
    p_true = proba[np.arange(len(y_true)), index]
    higher = (proba > p_true[:, None]).sum(axis=1)
    ties = (proba == p_true[:, None]).sum(axis=1) - 1
    conservative, optimistic = (higher + ties) < 2, higher < 2
    return {"windows": int(len(y_true)),
            "hit_rate_conservative": float(conservative.mean()) if len(y_true) else None,
            "hit_rate_optimistic": float(optimistic.mean()) if len(y_true) else None,
            "windows_affected_by_ties": int((conservative != optimistic).sum())}


NORMAL_ECON = {("normal", "incorrect_economizer_setpoint"), ("incorrect_economizer_setpoint", "normal")}


def forgive_normal_econ(y_true: np.ndarray, y_pred: np.ndarray, warm_idle: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """時窗全部保留；只在暖天時窗（看不出來就不判斷的條件）裡，「正常」與「Economizer 設定異常」互相判錯不算錯
    （把這種預測改成真實類別再計分），其他照算。"""
    forgiven = np.array([warm and (t, p) in NORMAL_ECON for t, p, warm in zip(y_true, y_pred, warm_idle)], dtype=bool)
    adjusted = np.array(y_pred, dtype=object).copy()
    adjusted[forgiven] = np.asarray(y_true, dtype=object)[forgiven]
    return adjusted.astype(str), forgiven


def econ_observable_mask(table, split: str) -> tuple[np.ndarray, np.ndarray]:
    """REPORT 第 2 節「Economizer 可觀測時窗」的定義套到評估時窗：回傳 (保留與否, 符合條件的分鐘數)。
    非 Economizer 的時窗一律保留（分鐘數 -1）。注意：要知道真實類別與故障設定值才算得出來，只能當參考。"""
    keep = np.ones(len(table), dtype=bool)
    minutes = np.full(len(table), -1)
    rows = {row["archive_member"]: row for row in manifest_rows({split})}
    econ = table.index[table["label"].to_numpy() == "incorrect_economizer_setpoint"]
    for member, positions in table.loc[econ].groupby("archive_member").groups.items():
        frame = econ_observability.load_with_occupancy(RELEASE_DIR / rows[member]["local_path"])
        number = econ_observability.file_number(Path(member).stem)
        for position in positions:
            start = pd.Timestamp(table.at[position, "window_id"].rsplit("_", 1)[1]).tz_localize(
                frame["timestamp"].dt.tz, ambiguous="NaT", nonexistent="NaT")
            piece = frame[(frame["timestamp"] >= start) & (frame["timestamp"] < start + pd.Timedelta(minutes=120))]
            m = econ_observability.minutes_in_band(piece, number)
            minutes[position] = m
            keep[position] = m >= econ_observability.MIN_MINUTES
    return keep, minutes


def forgiven_block(y_true, pred, baseline_pred, warm_idle) -> dict[str, Any]:
    ai_adjusted, ai_forgiven = forgive_normal_econ(y_true, pred, warm_idle)
    rule_adjusted, rule_forgiven = forgive_normal_econ(y_true, baseline_pred, warm_idle)
    return {
        "definition": "（組長 10/7 提議）時窗全部保留；只在暖天時窗（整段外氣都高於切換點＋1.5°C、風門也沒有異常打開，"
                      "和不看真實類別的排除用同一個條件）裡，「正常」與「Economizer 設定異常」互相判錯不算錯，其他照算。"
                      "暖天時窗的風門卡住、感測偏移照常計分（它們在暖天還看得出一部分）",
        "warm_windows": int(warm_idle.sum()),
        "ai": subset_scores(y_true, ai_adjusted) | {"forgiven_windows": int(ai_forgiven.sum())},
        "baseline": subset_scores(y_true, rule_adjusted) | {"forgiven_windows": int(rule_forgiven.sum())},
    }


def reference_metrics(table, split: str, y_true, pred, proba, kept, baseline_pred, x, bundle) -> dict[str, Any]:
    classes = list(bundle.classes)
    uncalibrated = np.array([str(c) for c in bundle.forest.classes_])[bundle.forest.predict_proba(x).argmax(axis=1)]
    observable, minutes = econ_observable_mask(table.reset_index(drop=True), split)
    warm_idle = ((table["econ_should_open_ratio"].to_numpy() == 0)
                 & (table["damper_open_when_should_close"].to_numpy() == 0))
    return {
        "note": REFERENCE_NOTE,
        "answered_only": {
            "definition": "只看 AI 有回答（沒被信心門檻或「看不出來」規則拒答）的時窗；規則版在同一批時窗上比。"
                          "這批時窗是 AI 自己挑的（有把握的才回答），對規則版不是公平比較",
            "ai": subset_scores(y_true[kept], pred[kept]),
            "baseline": subset_scores(y_true[kept], baseline_pred[kept]),
        },
        "uncalibrated_random_forest": {
            "definition": "校準前 Random Forest 機率最高的類別（系統輸出仍用校準後的；這個只當參考）",
            **classification_metrics(y_true, uncalibrated),
        },
        "top2": {
            "definition": "AI 校準後機率最高的兩類裡有沒有正確答案（不管有沒有拒答）；規則版沒有機率，不列",
            **top2_hits(proba, y_true, classes),
        },
        "excluding_unobservable": {
            "definition": "排除 REPORT 第 2 節定義下「看不出來」的 Economizer 時窗（啟用條件成立且外氣落在正確與故障設定值之間"
                          "的分鐘少於 15 分鐘）；其他類別的時窗都保留。這個定義要用到真實類別與故障設定值，系統執行時做不到，只能當參考；"
                          "macro-F1 只對留下來的時窗裡有出現的類別取平均",
            "excluded_windows": int((~observable).sum()),
            "economizer_windows_kept": int((observable & (y_true == "incorrect_economizer_setpoint")).sum()),
            "ai": subset_scores(y_true[observable], pred[observable]),
            "baseline": subset_scores(y_true[observable], baseline_pred[observable]),
        },
        "warm_normal_econ_forgiven": forgiven_block(y_true, pred, baseline_pred, warm_idle),
        "excluding_unobservable_label_free": {
            "definition": "（M3 提議的對照版本）不看真實類別：排除「整段外氣都高於切換點＋1.5°C、風門也沒有異常打開」的時窗，"
                          "也就是系統「看不出來就不判斷」規則的條件；不論真實類別都排除（正常與 Economizer 設定異常在這種時窗資料上相同）。"
                          "macro-F1 只對留下來的時窗裡有出現的類別取平均",
            "excluded_windows": int(warm_idle.sum()),
            "excluded_by_label": {label: int((warm_idle & (y_true == label)).sum()) for label in LABELS},
            "ai": subset_scores(y_true[~warm_idle], pred[~warm_idle]),
            "baseline": subset_scores(y_true[~warm_idle], baseline_pred[~warm_idle]),
        },
    }


def evaluate(split: str) -> dict[str, Any]:
    table = build_feature_table(split)
    y_true = table["label"].to_numpy()
    x = table[FEATURE_NAMES].to_numpy(np.float32)
    bundle = load_model(MODEL_PATH)
    classes = list(bundle.classes)
    proba = bundle.calibrator.predict_proba(x)
    pred = np.array(classes)[proba.argmax(axis=1)]
    kept_by_confidence = ~abstain_mask(proba, bundle.confidence_threshold, bundle.margin_threshold)
    unobservable = np.array([unobservable_reason(dict(zip(FEATURE_NAMES, row)), label) is not None
                             for row, label in zip(x, pred)])
    kept = kept_by_confidence & ~unobservable

    rules = baseline.load_rules()
    baseline_pred = np.array([baseline.classify(dict(zip(FEATURE_NAMES, row)), rules).label for row in x])

    y_binary = np.array([[label == c for c in classes] for label in y_true], dtype=int)
    pr_auc = {c: float(average_precision_score(y_binary[:, i], proba[:, i])) for i, c in enumerate(classes)}
    ece, reliability = expected_calibration_error(proba, y_true, classes)
    selective = classification_metrics(y_true[kept], pred[kept]) if kept.any() else None
    # 判斷依據解釋的是校準前的模型：記錄校準改變類別的時窗有多少（依據與類別對不上的程度）
    uncalibrated_pred = np.array([str(c) for c in bundle.forest.classes_])[bundle.forest.predict_proba(x).argmax(axis=1)]
    changed = uncalibrated_pred != pred

    metrics = {
        "split": split,
        "model_version": bundle.version,
        "model_sha256": bundle.sha256,
        "baseline_version": rules["version"],
        "windows": int(len(table)),
        "case_files": int(table["group_id"].nunique()),
        "windows_by_label": table["label"].value_counts().to_dict(),
        "ai": classification_metrics(y_true, pred) | {
            "macro_pr_auc": float(np.mean(list(pr_auc.values()))), "pr_auc": pr_auc,
            "ece": ece, "reliability": reliability,
        },
        "ai_with_abstention": {
            "confidence_threshold": bundle.confidence_threshold,
            "margin_threshold": bundle.margin_threshold,
            "coverage": float(kept.mean()),
            "coverage_confidence_only": float(kept_by_confidence.mean()),
            "abstained_unobservable": int((kept_by_confidence & unobservable).sum()),
            "selective_accuracy": float((pred[kept] == y_true[kept]).mean()) if kept.any() else None,
            "abstained_by_label": dict(Counter(y_true[~kept])),
            "kept_metrics": selective,
        },
        "baseline": classification_metrics(y_true, baseline_pred),
        "explanation_consistency": {
            "windows_class_changed_by_calibration": int(changed.sum()),
            "output_windows": int(kept.sum()),
            "output_windows_class_changed_by_calibration": int((changed & kept).sum()),
            "changed_pairs": [{"uncalibrated": a, "calibrated": b, "windows": n}
                              for (a, b), n in sorted(Counter(zip(uncalibrated_pred[changed].tolist(),
                                                                   pred[changed].tolist())).items())],
        },
        "quality_windows": quality_pass_stats(split),
        "quality_cases": quality_case_results(),
        "failure_cases": failure_cases(table, proba, pred, kept, bundle),
        "reference_metrics": reference_metrics(table, split, y_true, pred, proba, kept, baseline_pred, x, bundle),
    }

    out = REPORT_DIR / split
    out.mkdir(parents=True, exist_ok=True)
    curves = {}
    for i, c in enumerate(classes):
        precision, recall, _ = precision_recall_curve(y_binary[:, i], proba[:, i])
        curves[f"{c}（AP {pr_auc[c]:.2f}）"] = list(zip(recall.tolist(), precision.tolist()))
    (out / "pr_curves.svg").write_text(svg.line_chart(f"PR 曲線（{split}，one-vs-rest）", "Recall", "Precision", curves), encoding="utf-8", newline="\n")
    points = [(r["mean_confidence"], r["accuracy"]) for r in reliability]
    (out / "calibration.svg").write_text(svg.line_chart(
        f"校準圖（{split}，ECE {ece:.3f}）", "平均信心", "實際準確率", {"校準後 Random Forest": points}, diagonal=True), encoding="utf-8", newline="\n")
    (out / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(description="M3 評估：validation（開發用）或 locked test（組長正式評分）")
    parser.add_argument("--split", choices=["validation", "test"], required=True)
    parser.add_argument("--confirm-locked-test", action="store_true",
                        help="跑 test 必須加這個參數；看過 test 結果後不得再調整模型")
    args = parser.parse_args()
    if args.split == "test" and not args.confirm_locked_test:
        parser.error("test 是鎖定的正式測試集，只有組長跑正式分數時才加 --confirm-locked-test")
    metrics = evaluate(args.split)
    summary = {
        "ai_macro_f1": round(metrics["ai"]["macro_f1"], 4),
        "ai_macro_pr_auc": round(metrics["ai"]["macro_pr_auc"], 4),
        "ai_ece": round(metrics["ai"]["ece"], 4),
        "ai_fault_recall": {k: round(v, 4) for k, v in metrics["ai"]["fault_recall"].items()},
        "baseline_macro_f1": round(metrics["baseline"]["macro_f1"], 4),
        "ai_false_alarms": metrics["ai"]["false_alarms"],
        "ai_missed_faults": metrics["ai"]["missed_faults"],
        "baseline_false_alarms": metrics["baseline"]["false_alarms"],
        "baseline_missed_faults": metrics["baseline"]["missed_faults"],
        "coverage": round(metrics["ai_with_abstention"]["coverage"], 4),
        "quality_case_block_rate": metrics["quality_cases"].get("block_rate"),
    }
    ref = metrics["reference_metrics"]
    r4 = lambda v: None if v is None else round(v, 4)  # noqa: E731
    summary["reference_only（不用來選方法、不跟門檻比）"] = {
        "answered_only_ai_accuracy_macro_f1": [ref["answered_only"]["ai"]["windows"], r4(ref["answered_only"]["ai"]["accuracy"]),
                                               r4(ref["answered_only"]["ai"]["macro_f1"])],
        "answered_only_baseline_accuracy_macro_f1": [r4(ref["answered_only"]["baseline"]["accuracy"]),
                                                     r4(ref["answered_only"]["baseline"]["macro_f1"])],
        "uncalibrated_rf_macro_f1": r4(ref["uncalibrated_random_forest"]["macro_f1"]),
        "top2_conservative_optimistic": [r4(ref["top2"]["hit_rate_conservative"]), r4(ref["top2"]["hit_rate_optimistic"])],
        "excluding_unobservable_macro_f1_ai_baseline": [r4(ref["excluding_unobservable"]["ai"]["macro_f1"]),
                                                        r4(ref["excluding_unobservable"]["baseline"]["macro_f1"])],
        "warm_normal_econ_forgiven_macro_f1_ai_baseline": [r4(ref["warm_normal_econ_forgiven"]["ai"]["macro_f1"]),
                                                           r4(ref["warm_normal_econ_forgiven"]["baseline"]["macro_f1"])],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"完整結果：{REPORT_DIR / args.split}")


if __name__ == "__main__":
    main()
