"""
決定規則版門檻：只用 train 做網格搜尋，目標是四類 macro-F1。
validation 只拿來報告，不參與選門檻；test 完全不讀。

執行：python -m app.modules.fault_analysis.pipeline.fit_baseline
"""

import itertools
import json

import numpy as np
from sklearn.metrics import f1_score

from app.modules.fault_analysis.baseline import RULES_PATH, classify
from app.modules.fault_analysis.domain import KNOWN_LABELS
from app.modules.fault_analysis.features import FEATURE_NAMES
from app.modules.fault_analysis.pipeline.dataset import build_feature_table

VERSION = "rule-baseline-v1"
GRID = {
    "bias_low_c": [-8.0, -7.0, -6.0, -5.0, -4.5, -4.0, -3.5, -3.0],
    "bias_high_c": [1.0, 1.5, 2.0, 2.5, 3.0],
    "economizer_favorable_min_ratio": [0.3, 0.5, 0.7, 0.9, 1.01],
    "economizer_min_position_ratio": [0.5, 0.8, 0.95, 1.0],
}


def predict(table, rules) -> list[str]:
    return [classify(dict(zip(FEATURE_NAMES, row)), rules).label for row in table[FEATURE_NAMES].to_numpy()]


def macro_f1(table, rules) -> float:
    return f1_score(table["label"], predict(table, rules), labels=list(KNOWN_LABELS), average="macro", zero_division=0)


def main() -> None:
    train = build_feature_table("train")
    best, best_score = None, -np.inf
    for values in itertools.product(*GRID.values()):
        rules = dict(zip(GRID, values), version=VERSION)
        if rules["bias_low_c"] >= rules["bias_high_c"]:
            continue
        score = macro_f1(train, rules)
        if score > best_score:
            best, best_score = rules, score
    best["fitted_on"] = "train"
    best["train_macro_f1"] = round(float(best_score), 4)
    best["grid"] = GRID
    RULES_PATH.parent.mkdir(parents=True, exist_ok=True)
    RULES_PATH.write_text(json.dumps(best, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    validation = build_feature_table("validation")
    print(json.dumps({k: v for k, v in best.items() if k != "grid"}, ensure_ascii=False))
    print(f"validation macro-F1（只報告，不用來選門檻）：{macro_f1(validation, best):.4f}")


if __name__ == "__main__":
    main()
