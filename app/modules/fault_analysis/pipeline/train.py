"""
訓練 AI 模型（docs/03 第 6 節）。

1. 只用 train 訓練 Random Forest；class_weight="balanced" 處理類別不平衡。
2. 超參數只看 validation macro-F1 挑選（小網格）。
3. 用 validation 做機率校準：sigmoid／temperature／isotonic 三種都試，
   各自在 validation 上決定拒答門檻，選「selective accuracy ≥ TARGET 下 coverage 最大」的方法。
4. 拒答門檻：在 selective accuracy ≥ TARGET 的前提下，保留最多的判斷。
⚠️ 校準與門檻用同一份 validation，validation 上的校準後指標會偏樂觀；正式成績以組長跑的 locked test 為準。
test 完全不讀。模型存成 scikit-learn pickle（純 CPU，Mac ARM64 可載入）。

執行：python -m app.modules.fault_analysis.pipeline.train
"""

import json
import platform
from datetime import datetime, timezone

import numpy as np
import sklearn
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import RandomForestClassifier
from sklearn.frozen import FrozenEstimator
from sklearn.metrics import f1_score

from app.modules.fault_analysis.domain import KNOWN_LABELS
from app.modules.fault_analysis.features import FEATURE_NAMES, FEATURE_VERSION
from app.modules.fault_analysis.model import ARTIFACT_DIR, MODEL_PATH, ModelBundle, file_sha256, save_model
from app.modules.fault_analysis.pipeline.dataset import build_feature_table
from app.modules.fault_analysis.quality import QUALITY_RULES

MODEL_VERSION = "rtu-fault-rf-v1.0.0"
SEED = 20260928
TARGET_SELECTIVE_ACCURACY = 0.85
PARAM_GRID = [
    {"max_depth": depth, "min_samples_leaf": leaf, "max_features": features}
    for depth in (None, 8, 4)
    for leaf in (1, 5, 15)
    for features in ("sqrt", 0.5)
]
CONFIDENCE_GRID = [round(x, 2) for x in np.arange(0.30, 0.96, 0.05)]
MARGIN_GRID = [0.0, 0.05, 0.1, 0.15, 0.2, 0.3]
CALIBRATION_METHODS = ("sigmoid", "temperature", "isotonic")


def fit_forest(x: np.ndarray, y: np.ndarray, params: dict) -> RandomForestClassifier:
    forest = RandomForestClassifier(
        n_estimators=300, class_weight="balanced", random_state=SEED, n_jobs=-1, **params)
    return forest.fit(x, y)


def abstain_mask(proba: np.ndarray, confidence: float, margin: float) -> np.ndarray:
    ordered = np.sort(proba, axis=1)
    return (ordered[:, -1] < confidence) | (ordered[:, -1] - ordered[:, -2] < margin)


def choose_thresholds(proba: np.ndarray, y_true: np.ndarray, classes: np.ndarray) -> dict:
    """在 validation 上找門檻：先要求 selective accuracy ≥ 目標，再讓 coverage 最大。"""
    pred = classes[proba.argmax(axis=1)]
    options = []
    for confidence in CONFIDENCE_GRID:
        for margin in MARGIN_GRID:
            keep = ~abstain_mask(proba, confidence, margin)
            coverage = keep.mean()
            accuracy = (pred[keep] == y_true[keep]).mean() if keep.any() else 0.0
            options.append((confidence, margin, float(coverage), float(accuracy)))
    feasible = [o for o in options if o[3] >= TARGET_SELECTIVE_ACCURACY and o[2] > 0]
    if feasible:
        confidence, margin, coverage, accuracy = max(feasible, key=lambda o: (o[2], o[3], -o[0]))
        rule = f"selective_accuracy>={TARGET_SELECTIVE_ACCURACY} 下 coverage 最大"
    else:
        candidates = [o for o in options if o[2] >= 0.3] or options
        confidence, margin, coverage, accuracy = max(candidates, key=lambda o: (o[3], o[2]))
        rule = f"達不到 selective_accuracy {TARGET_SELECTIVE_ACCURACY}；改取 coverage>=0.3 下 accuracy 最高"
    return {"confidence": float(confidence), "margin": float(margin), "coverage": coverage,
            "selective_accuracy": accuracy, "rule": rule}


def main() -> None:
    train = build_feature_table("train")
    validation = build_feature_table("validation")
    x_train, y_train = train[FEATURE_NAMES].to_numpy(np.float32), train["label"].to_numpy()
    x_val, y_val = validation[FEATURE_NAMES].to_numpy(np.float32), validation["label"].to_numpy()

    search = []
    for params in PARAM_GRID:
        forest = fit_forest(x_train, y_train, params)
        score = f1_score(y_val, forest.predict(x_val), labels=list(KNOWN_LABELS), average="macro", zero_division=0)
        search.append({"params": params, "validation_macro_f1": round(float(score), 4)})
    best = max(search, key=lambda s: s["validation_macro_f1"])
    forest = fit_forest(x_train, y_train, best["params"])
    # 推論改成單執行緒：多執行緒加總各棵樹的順序不固定，會造成極小的浮點差異，
    # 再經過校準後的同分排序，會讓 PR-AUC 等指標每次重跑都不一樣。
    forest.set_params(n_jobs=1)

    calibration_search = []
    for method in CALIBRATION_METHODS:
        candidate = CalibratedClassifierCV(FrozenEstimator(forest), method=method).fit(x_val, y_val)
        found = choose_thresholds(candidate.predict_proba(x_val), y_val, candidate.classes_)
        calibration_search.append({"method": method, "calibrator": candidate, "thresholds": found})
    chosen = max(calibration_search, key=lambda c: (
        c["thresholds"]["selective_accuracy"] >= TARGET_SELECTIVE_ACCURACY, c["thresholds"]["coverage"]))
    calibrator, thresholds = chosen["calibrator"], chosen["thresholds"]
    classes = calibrator.classes_

    bundle = ModelBundle(
        version=MODEL_VERSION,
        classes=[str(c) for c in classes],
        feature_names=list(FEATURE_NAMES),
        forest=forest,
        calibrator=calibrator,
        confidence_threshold=thresholds["confidence"],
        margin_threshold=thresholds["margin"],
        sklearn_version=sklearn.__version__,
    )
    save_model(bundle)

    card = {
        "model_version": MODEL_VERSION,
        "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "algorithm": "RandomForestClassifier(n_estimators=300, class_weight=balanced) + validation calibration",
        "seed": SEED,
        "feature_version": FEATURE_VERSION,
        "quality_rules_version": QUALITY_RULES["version"],
        "features": FEATURE_NAMES,
        "train": {"windows": int(len(train)), "case_files": int(train["group_id"].nunique()),
                  "windows_by_label": train["label"].value_counts().to_dict()},
        "validation": {"windows": int(len(validation)), "case_files": int(validation["group_id"].nunique()),
                       "windows_by_label": validation["label"].value_counts().to_dict()},
        "hyperparameter_search": search,
        "selected_params": best["params"],
        "calibration": {
            "method": chosen["method"], "fitted_on": "validation",
            "selection_rule": f"selective_accuracy>={TARGET_SELECTIVE_ACCURACY} 下 coverage 最大",
            "candidates": [{"method": c["method"], **{k: v for k, v in c["thresholds"].items() if k != "rule"}}
                           for c in calibration_search],
        },
        "abstention": thresholds | {"target_selective_accuracy": TARGET_SELECTIVE_ACCURACY, "fitted_on": "validation"},
        "artifact": {"path": MODEL_PATH.name, "sha256": file_sha256(MODEL_PATH), "format": "pickle (scikit-learn, CPU only)"},
        "environment": {"python": platform.python_version(), "sklearn": sklearn.__version__,
                        "numpy": np.__version__, "platform": platform.platform()},
        "test_used": False,
    }
    (ARTIFACT_DIR / "model_manifest.json").write_text(json.dumps(card, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({k: card[k] for k in ("selected_params", "abstention")}, ensure_ascii=False, indent=2))
    print("validation macro-F1（未校準、未拒答）:", best["validation_macro_f1"])
    # 模型檔雜湊：10/25 release manifest 記的是組長在正式 Mac 上重新訓練印出來的這個值（可能跟這台不同，見 MODEL_CARD.md）。
    print(f"模型檔 {MODEL_PATH.name} 的 SHA-256: {card['artifact']['sha256']}")


if __name__ == "__main__":
    main()
