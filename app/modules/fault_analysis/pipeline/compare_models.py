"""
三種模型比較：Random Forest／LightGBM／XGBoost（docs/03 第 6 節、_m3_notes/09）。

規則在比較之前就先定好，寫在 `_m3_notes/09_三種模型比較的事先規則.md`，不因結果回頭修改：

  - 三種模型各自用同樣大小（18 組）的超參數網格，只用 train 訓練、只用 validation 挑超參數，
    完全不讀 test；類別不平衡用 balanced（Random Forest／LightGBM 用 class_weight，
    XGBoost 用 balanced sample weight）。
  - 比較指標是各模型最佳超參數在 validation 上的「未校準」macro-F1（和原本挑 Random Forest
    超參數用的指標相同）；校準後的數字對每個模型都偏樂觀，不拿來選。
  - 只有比 Random Forest 高 0.03 以上才換；兩種都高 0.03 以上時選較高的（choose_family）。

Random Forest 直接重用 train.py 的 PARAM_GRID／fit_forest，最佳超參數與 validation macro-F1
必須重現 artifacts/model_manifest.json 記錄的結果（0.473），對不上就停下來（不繼續往下跑）。

只跑 validation，沒有 --split 這個選項（故意不做，避免不小心讀到 test）。

執行：python -m app.modules.fault_analysis.pipeline.compare_models
輸出：app/modules/fault_analysis/reports/validation/model_comparison.json
"""

import json
import platform
import sys

import numpy as np
import sklearn
from sklearn.calibration import CalibratedClassifierCV
from sklearn.frozen import FrozenEstimator
from sklearn.metrics import average_precision_score, f1_score
from sklearn.utils.class_weight import compute_sample_weight

from app.modules.fault_analysis.domain import KNOWN_LABELS
from app.modules.fault_analysis.features import FEATURE_NAMES
from app.modules.fault_analysis.model import ARTIFACT_DIR
from app.modules.fault_analysis.pipeline import train as train_pipeline
from app.modules.fault_analysis.pipeline.dataset import build_feature_table
from app.modules.fault_analysis.pipeline.evaluate import classification_metrics, expected_calibration_error
from app.modules.fault_analysis.service import unobservable_reason

PROTOCOL_PATH = "_m3_notes/09_三種模型比較的事先規則.md"
MANIFEST_PATH = ARTIFACT_DIR / "model_manifest.json"
REPORT_PATH = ARTIFACT_DIR.parent / "reports" / "validation" / "model_comparison.json"

SEED = train_pipeline.SEED
TARGET_SELECTIVE_ACCURACY = train_pipeline.TARGET_SELECTIVE_ACCURACY
CALIBRATION_METHODS = train_pipeline.CALIBRATION_METHODS

CLASS_ORDER = list(KNOWN_LABELS)
LABEL_TO_INDEX = {label: index for index, label in enumerate(CLASS_ORDER)}

RF_GRID = train_pipeline.PARAM_GRID
LGBM_GRID = [
    {"num_leaves": leaves, "min_child_samples": samples, "colsample_bytree": colsample}
    for leaves in (7, 15, 31)
    for samples in (5, 20, 50)
    for colsample in (0.5, 1.0)
]
XGB_GRID = [
    {"max_depth": depth, "min_child_weight": weight, "colsample_bytree": colsample}
    for depth in (2, 4, 6)
    for weight in (1, 5, 15)
    for colsample in (0.5, 1.0)
]

BASELINE_FAMILY = "random_forest"
MIN_GAIN = 0.03


def choose_family(results: dict[str, float], baseline_family: str = BASELINE_FAMILY, min_gain: float = MIN_GAIN) -> str:
    """事先規則第 2 條：只有比 baseline 高 min_gain 以上才換；若多個都達標，選最高的。"""
    baseline_score = results[baseline_family]
    candidates = {family: score for family, score in results.items()
                  if family != baseline_family and score - baseline_score >= min_gain}
    if not candidates:
        return baseline_family
    return max(candidates, key=lambda family: candidates[family])


def _raw_macro_f1(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    return round(float(f1_score(y_true, y_pred, labels=CLASS_ORDER, average="macro", zero_division=0)), 4)


def _fit_random_forest(x: np.ndarray, y: np.ndarray, params: dict):
    return train_pipeline.fit_forest(x, y, params)


def _fit_lightgbm(x: np.ndarray, y: np.ndarray, params: dict):
    from lightgbm import LGBMClassifier   # 只有跑這個比較才需要；API 執行不用裝 lightgbm

    model = LGBMClassifier(
        n_estimators=300, learning_rate=0.05, class_weight="balanced",
        random_state=SEED, n_jobs=1, deterministic=True, force_row_wise=True, verbose=-1,
        **params,
    )
    return model.fit(x, y)


def _fit_xgboost(x: np.ndarray, y_encoded: np.ndarray, sample_weight: np.ndarray, params: dict):
    from xgboost import XGBClassifier   # 只有跑這個比較才需要；API 執行不用裝 xgboost

    model = XGBClassifier(
        n_estimators=300, learning_rate=0.05, tree_method="hist",
        random_state=SEED, n_jobs=1, **params,
    )
    return model.fit(x, y_encoded, sample_weight=sample_weight)


def _search_random_forest(x_train, y_train, x_val, y_val):
    search = []
    for params in RF_GRID:
        forest = _fit_random_forest(x_train, y_train, params)
        # 預測前固定單執行緒：多執行緒加總各棵樹的機率順序不固定，會讓 macro-F1 每次重跑有極小差異
        # （沿用 train.py 對最終模型的作法，這裡對網格裡每一組都做，確保整份比較可重現）。
        forest.set_params(n_jobs=1)
        score = _raw_macro_f1(y_val, forest.predict(x_val))
        search.append({"params": params, "validation_macro_f1": score})
    best = max(search, key=lambda item: item["validation_macro_f1"])
    forest = _fit_random_forest(x_train, y_train, best["params"])
    forest.set_params(n_jobs=1)
    return search, best, forest


def _search_lightgbm(x_train, y_train, x_val, y_val):
    search = []
    for params in LGBM_GRID:
        model = _fit_lightgbm(x_train, y_train, params)
        score = _raw_macro_f1(y_val, model.predict(x_val))
        search.append({"params": params, "validation_macro_f1": score})
    best = max(search, key=lambda item: item["validation_macro_f1"])
    model = _fit_lightgbm(x_train, y_train, best["params"])
    return search, best, model


def _search_xgboost(x_train, y_train, x_val, y_val):
    y_train_encoded = np.array([LABEL_TO_INDEX[label] for label in y_train])
    sample_weight = compute_sample_weight("balanced", y_train)
    search = []
    for params in XGB_GRID:
        model = _fit_xgboost(x_train, y_train_encoded, sample_weight, params)
        pred = np.array(CLASS_ORDER)[model.predict(x_val)]
        score = _raw_macro_f1(y_val, pred)
        search.append({"params": params, "validation_macro_f1": score})
    best = max(search, key=lambda item: item["validation_macro_f1"])
    model = _fit_xgboost(x_train, y_train_encoded, sample_weight, best["params"])
    return search, best, model


def _check_rf_reproduces_manifest(best: dict) -> float:
    """事先確認：Random Forest 重跑同一份網格，最佳超參數與 validation macro-F1 要對得上
    artifacts/model_manifest.json（部署模型訓練時記錄的結果）。對不上就停下來，不繼續比較。
    """
    if not MANIFEST_PATH.exists():
        raise SystemExit(f"找不到 {MANIFEST_PATH}，無法確認 Random Forest 是否重現，已停止。")
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    expected_params = manifest["selected_params"]
    expected_score = next(
        (item["validation_macro_f1"] for item in manifest["hyperparameter_search"] if item["params"] == expected_params),
        None,
    )
    if expected_score is None or best["params"] != expected_params or abs(best["validation_macro_f1"] - expected_score) > 1e-6:
        raise SystemExit(
            "Random Forest 沒有重現 model_manifest.json 的結果，已停止。\n"
            f"  manifest：{expected_params} -> {expected_score}\n"
            f"  這次重跑：{best['params']} -> {best['validation_macro_f1']}\n"
            "請檢查環境（scikit-learn 版本、特徵表快取、seed）是否與訓練部署模型時一致。"
        )
    return expected_score


def _calibrate_and_evaluate(model, y_val_for_fit: np.ndarray, table_val, decode=None) -> dict:
    """和 train.py 相同的校準流程：sigmoid／temperature／isotonic 三選一（validation 上
    selective accuracy ≥ 目標下 coverage 最大），再算 evaluate.py 報告的全部 validation 指標。

    y_val_for_fit：擬合校準器用的標籤（Random Forest／LightGBM 用原始字串；XGBoost 用編碼後整數，
    decode 把 classes_ 換回字串標籤）。
    """
    x_val = table_val[FEATURE_NAMES].to_numpy(np.float32)
    y_true = table_val["label"].to_numpy()

    calibration_search = []
    for method in CALIBRATION_METHODS:
        candidate = CalibratedClassifierCV(FrozenEstimator(model), method=method).fit(x_val, y_val_for_fit)
        proba = candidate.predict_proba(x_val)
        thresholds = train_pipeline.choose_thresholds(proba, y_val_for_fit, candidate.classes_)
        calibration_search.append({"method": method, "calibrator": candidate, "proba": proba, "thresholds": thresholds})
    chosen = max(calibration_search, key=lambda c: (
        c["thresholds"]["selective_accuracy"] >= TARGET_SELECTIVE_ACCURACY, c["thresholds"]["coverage"]))

    proba = chosen["proba"]
    classes = chosen["calibrator"].classes_
    labels = [decode(c) for c in classes] if decode else [str(c) for c in classes]
    thresholds = chosen["thresholds"]

    pred = np.array(labels)[proba.argmax(axis=1)]
    kept_by_confidence = ~train_pipeline.abstain_mask(proba, thresholds["confidence"], thresholds["margin"])
    unobservable = np.array([
        unobservable_reason(dict(zip(FEATURE_NAMES, row)), label) is not None
        for row, label in zip(x_val, pred)
    ])
    kept = kept_by_confidence & ~unobservable

    y_binary = np.array([[label == c for c in labels] for label in y_true], dtype=int)
    pr_auc = {c: float(average_precision_score(y_binary[:, i], proba[:, i])) for i, c in enumerate(labels)}
    ece, _reliability = expected_calibration_error(proba, y_true, labels)

    metrics = classification_metrics(y_true, pred) | {
        "macro_pr_auc": float(np.mean(list(pr_auc.values()))),
        "pr_auc": pr_auc,
        "ece": ece,
    }
    ai_with_abstention = {
        "confidence_threshold": thresholds["confidence"],
        "margin_threshold": thresholds["margin"],
        "coverage": float(kept.mean()),
        "coverage_confidence_only": float(kept_by_confidence.mean()),
        "selective_accuracy": float((pred[kept] == y_true[kept]).mean()) if kept.any() else None,
        "kept_metrics": classification_metrics(y_true[kept], pred[kept]) if kept.any() else None,
    }
    return {
        "calibration_method": chosen["method"],
        "calibration_candidates": [
            {"method": c["method"], **{k: v for k, v in c["thresholds"].items() if k != "rule"}}
            for c in calibration_search
        ],
        "metrics": metrics,
        "ai_with_abstention": ai_with_abstention,
    }


def _family_report(name: str, search: list[dict], best: dict, calibrated: dict, extra: dict | None = None) -> dict:
    report = {
        "grid_search": search,
        "best_params": best["params"],
        "raw_validation_macro_f1": best["validation_macro_f1"],
        **calibrated,
    }
    if extra:
        report.update(extra)
    return report


def _print_summary(results: dict[str, dict], raw_scores: dict[str, float], decision: str) -> None:
    print(f"{'model':<14} {'raw macro-F1':>12} {'calibrated macro-F1':>20} {'method':>11} "
          f"{'macro PR-AUC':>12} {'ECE':>8} {'coverage':>9} {'sel.acc':>8}")
    for family, data in results.items():
        metrics = data["metrics"]
        abstention = data["ai_with_abstention"]
        marker = " <= 採用" if family == decision else ""
        print(f"{family:<14} {raw_scores[family]:>12.4f} {metrics['macro_f1']:>20.4f} "
              f"{data['calibration_method']:>11} {metrics['macro_pr_auc']:>12.4f} {metrics['ece']:>8.4f} "
              f"{abstention['coverage']:>9.4f} {(abstention['selective_accuracy'] or 0):>8.4f}{marker}")


def main() -> None:
    train_table = build_feature_table("train")
    val_table = build_feature_table("validation")
    x_train = train_table[FEATURE_NAMES].to_numpy(np.float32)
    y_train = train_table["label"].to_numpy()
    x_val = val_table[FEATURE_NAMES].to_numpy(np.float32)
    y_val = val_table["label"].to_numpy()

    results: dict[str, dict] = {}

    rf_search, rf_best, rf_model = _search_random_forest(x_train, y_train, x_val, y_val)
    expected_score = _check_rf_reproduces_manifest(rf_best)
    rf_calibrated = _calibrate_and_evaluate(rf_model, y_val, val_table)
    results["random_forest"] = _family_report(
        "random_forest", rf_search, rf_best, rf_calibrated,
        extra={"reproduces_model_manifest": {"expected_validation_macro_f1": expected_score}})

    from lightgbm import __version__ as lightgbm_version
    from xgboost import __version__ as xgboost_version

    lgbm_search, lgbm_best, lgbm_model = _search_lightgbm(x_train, y_train, x_val, y_val)
    lgbm_calibrated = _calibrate_and_evaluate(lgbm_model, y_val, val_table)
    results["lightgbm"] = _family_report("lightgbm", lgbm_search, lgbm_best, lgbm_calibrated)

    xgb_search, xgb_best, xgb_model = _search_xgboost(x_train, y_train, x_val, y_val)
    y_val_encoded = np.array([LABEL_TO_INDEX[label] for label in y_val])
    xgb_calibrated = _calibrate_and_evaluate(xgb_model, y_val_encoded, val_table, decode=lambda c: CLASS_ORDER[int(c)])
    results["xgboost"] = _family_report("xgboost", xgb_search, xgb_best, xgb_calibrated)

    raw_scores = {family: data["raw_validation_macro_f1"] for family, data in results.items()}
    decision = choose_family(raw_scores)
    if decision == BASELINE_FAMILY:
        best_other = max((f for f in raw_scores if f != BASELINE_FAMILY), key=lambda f: raw_scores[f])
        gain = raw_scores[best_other] - raw_scores[BASELINE_FAMILY]
        reason = (f"沒有模型的未校準 validation macro-F1 比 {BASELINE_FAMILY} 高 {MIN_GAIN} 以上"
                  f"（最高的是 {best_other}，領先 {gain:.4f}）；依事先規則維持 {BASELINE_FAMILY}。")
    else:
        gain = raw_scores[decision] - raw_scores[BASELINE_FAMILY]
        reason = (f"{decision} 的未校準 validation macro-F1 比 {BASELINE_FAMILY} 高 {gain:.4f}"
                  f"（≥ {MIN_GAIN}，且是所有超過門檻的模型中最高的）；依事先規則改用 {decision}。")

    report = {
        "protocol": PROTOCOL_PATH,
        "seed": SEED,
        "package_versions": {
            "python": platform.python_version(),
            "sklearn": sklearn.__version__,
            "numpy": np.__version__,
            "lightgbm": lightgbm_version,
            "xgboost": xgboost_version,
        },
        "data": {
            "train": {"windows": int(len(train_table)), "case_files": int(train_table["group_id"].nunique())},
            "validation": {"windows": int(len(val_table)), "case_files": int(val_table["group_id"].nunique())},
        },
        "selection_rule": (
            f"比較未校準 validation macro-F1；只有比 {BASELINE_FAMILY} 高 {MIN_GAIN} 以上才換，"
            f"多個都達標時選最高的（{PROTOCOL_PATH} 規則 1、2）"
        ),
        "families": results,
        "raw_validation_macro_f1": raw_scores,
        "decision": decision,
        "decision_reason": reason,
        "test_used": False,
    }

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    _print_summary(results, raw_scores, decision)
    print(f"決定：{decision}（{reason}）")
    print(f"完整結果：{REPORT_PATH}")


if __name__ == "__main__":
    main()
