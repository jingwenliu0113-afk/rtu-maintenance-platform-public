"""
AI 方法：Random Forest 四類分類＋validation 校準＋低信心拒答（docs/03 第 6 節）。

判斷依據用「逐節點貢獻」（tree path decomposition，又稱 Saabas 法）：
沿著每棵樹的判斷路徑，把每次分岔造成的類別機率變化記到該分岔的特徵上，
所有樹平均後，bias＋各特徵貢獻 = 校準前 Random Forest 輸出的機率（可驗證，見 tests）。
這是契約允許的「SHAP 或等價局部特徵貢獻」。它只是「模型判斷依據」，不是故障的因果證明；
而且解釋的是校準前的機率，不是校準後的信心（回應的 data.explanation 會標明，見 service.py）。

模型存成 scikit-learn pickle（純 CPU，Mac ARM64 可載入，不含 CUDA 物件）。
"""

import hashlib
import pickle
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import sklearn

ARTIFACT_DIR = Path(__file__).resolve().parent / "artifacts"
MODEL_PATH = ARTIFACT_DIR / "rf_model.pkl"


class ModelUnavailable(Exception):
    """模型檔不存在、損毀或版本不符。呼叫端要退回規則版並留 audit。"""


@dataclass
class ModelBundle:
    version: str
    classes: list[str]
    feature_names: list[str]
    forest: Any                       # RandomForestClassifier（未校準，用來算貢獻）
    calibrator: Any                   # 校準後的機率模型（predict_proba）
    confidence_threshold: float       # 低於此值 → unknown
    margin_threshold: float           # 前兩名機率差小於此值 → unknown（類別接近）
    sklearn_version: str              # 訓練時的 scikit-learn 版本；載入環境不同就不使用
    sha256: str = ""


_cache: dict[str, ModelBundle] = {}


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_model(path: Path = MODEL_PATH) -> ModelBundle:
    key = str(path)
    if key in _cache:
        return _cache[key]
    if not path.exists():
        raise ModelUnavailable("模型檔不存在")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")   # 版本不符的警告改由下面明確檢查
            with path.open("rb") as handle:
                payload = pickle.load(handle)
        bundle = ModelBundle(**payload)
    except Exception as exc:  # 檔案損毀、欄位不符、套件無法還原
        raise ModelUnavailable("模型檔無法載入") from exc
    if bundle.sklearn_version != sklearn.__version__:
        raise ModelUnavailable(
            f"模型以 scikit-learn {bundle.sklearn_version} 訓練，目前環境是 {sklearn.__version__}，請重新訓練")
    bundle.sha256 = file_sha256(path)
    _cache[key] = bundle
    return bundle


def save_model(bundle: ModelBundle, path: Path = MODEL_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {k: v for k, v in bundle.__dict__.items() if k != "sha256"}
    with path.open("wb") as handle:
        pickle.dump(payload, handle, protocol=pickle.HIGHEST_PROTOCOL)
    _cache.pop(str(path), None)


def clear_cache() -> None:
    _cache.clear()


def forest_contributions(forest: Any, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """
    回傳 (bias, contributions)：
      bias          shape (n_classes,)
      contributions shape (n_features, n_classes)
    bias + contributions.sum(axis=0) == forest.predict_proba([x])[0]
    """
    x = np.asarray(x, dtype=np.float32).reshape(1, -1)
    n_features = x.shape[1]
    n_classes = len(forest.classes_)
    bias = np.zeros(n_classes)
    contributions = np.zeros((n_features, n_classes))

    for estimator in forest.estimators_:
        tree = estimator.tree_
        values = tree.value[:, 0, :]
        values = values / values.sum(axis=1, keepdims=True)
        path = estimator.decision_path(x).indices   # 由根到葉的節點（遞增順序）
        bias += values[path[0]]
        for parent, child in zip(path[:-1], path[1:]):
            contributions[tree.feature[parent]] += values[child] - values[parent]

    count = len(forest.estimators_)
    return bias / count, contributions / count
