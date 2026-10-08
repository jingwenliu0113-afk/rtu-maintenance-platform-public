"""
M1 第 6 步 B：機器學習判斷影響程度（docs/01 第 7.2 節第 7 點；tasks/M1 第 6 步 B，組長 2026-10-07 加）

**正式流程不用這個模型**：API（router.py）和頁面都不會 import 這支程式，這裡只做離線比較。
在 development＋validation 已確認的 40 筆上，用 scikit-learn 小分類器只判斷 impact_level，
跟正式規則版、Gemma 4（組長在正式 Mac 跑的結果檔）、「一律猜最多的那一級」四種方法比較。

    python -m app.modules.intake.experiments.impact_classifier

- 資料：evaluate.load_cases() 預設的 development＋validation 已確認案件；不讀 holdout（鎖定測試）和 selection_pool
- 輸入：只用報修人說的話（role 是 reporter 的句子照順序接起來），先用 textnorm.normalize 正規化。
  客服的句子是產生資料時 AI 寫的，不用（規則版也只看報修人的話）
- 答案：ground_truth.fields.impact_level；沒講影響（列在缺漏）的算 unknown
- 模型：字元 1～3 字的 TF-IDF 接邏輯斯迴歸（class_weight="balanced"）；對照組一律猜最多的那一級。
  參數事先寫死，不看結果回頭調
- 評估：留一交叉驗證（每次 39 筆訓練、1 筆測試，輪 40 次），cross_val_predict 拿到每一筆在「模型沒看過它」時的預測；
  向量化放在 Pipeline 裡，每一輪只用那 39 筆建字典
- `safety_concern` 不做：80 筆裡沒有一筆是「有安全疑慮」，沒辦法訓練

結果存在 app/modules/intake/evaluation/（檔名有 _ml_impact_），終端機印出比較表。
"""

import json
import platform
import statistics
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy
import sklearn
from sklearn.dummy import DummyClassifier
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import LeaveOneOut, cross_val_predict, cross_validate
from sklearn.pipeline import Pipeline

from app.modules.intake import evaluate
from app.modules.intake.draft import RULE_VERSION
from app.modules.intake.review_sheet import CASES
from app.modules.intake.textnorm import normalize

ROOT = Path(__file__).resolve().parents[4]
EXPERIMENT_VERSION = "m1-impact-ml-v1"
MODEL_DESCRIPTION = ('Pipeline(TfidfVectorizer(analyzer="char", ngram_range=(1, 3)), '
                     'LogisticRegression(class_weight="balanced", max_iter=1000))')
# 影響程度的等級（docs/01 第 4.2 節），表格照這個順序；unknown 以外的是「具體的等級」
LEVELS = ("none", "low", "medium", "high", "unknown")
SPECIFIC = {"none", "low", "medium", "high"}
METHODS = {"rule": "規則版（正式流程）", "gemma": "Gemma 4（離線）", "ml": "機器學習",
           "most_frequent": "一律猜最多的那一級"}

DEFINITIONS = {
    "field_f1": "影響程度的欄位 F1：跟 evaluate.FieldScore 同一套算法。答案列為缺漏（沒講影響）時，"
                "留空或填 unknown 都算對；填了具體等級算 FP。",
    "accuracy": "accuracy：40 筆裡等級完全一樣的比例；沒填當成 unknown。",
    "metrics_by_split": "同一套算法分 development、validation 各算一次。規則是看著 development 寫的，"
                        "validation 才是規則沒看過的資料。",
    "recall": "各級 recall：答案是這一級的案件裡，方法也判成這一級的比例（沒填當成 unknown）。",
    "confusion": "混淆矩陣：列是答案、欄是方法判的等級（沒填當成 unknown）。",
    "unknown_filled_rate": "答案是不明（unknown）卻硬填一個具體等級的比例：越低越好，填了等於替報修人編答案。",
    "timing": "處理時間：規則版是本機每則訊息的處理時間；Gemma 4 是組長正式 Mac 上每個案件呼叫一次模型的時間"
              "（結果檔的數字）；機器學習是本機訓練一次（40 筆）的時間，和每個案件預測的時間。機器不同，只能看數量級。",
}
LIMITATIONS = [
    "只有 40 筆，每個等級只有十幾筆以下（各級筆數見 metrics 的 support），每一輪只用 39 筆訓練，差一兩筆分數就會變很多。",
    "規則是看著 development 寫的，規則版的分數偏樂觀（validation 10 筆的欄位 macro-F1 只有 0.650）。",
    "資料都是同一套產生器做的，分數可能偏樂觀，不能當成真實報修情境的準確率（docs/01 第 11 節）。",
    "機器學習的參數事先寫死、沒有調整；留一交叉驗證在這麼少的資料上變異很大。",
    "規則版一句一句收、機器學習把報修人的話接起來一次判斷、Gemma 4 看完整段對話（含客服），輸入方式不同。",
    "資料裡沒有 none（沒有影響）這一級，所以這一級沒有比到。",
]


# ---------- 資料 ----------

def load(path: Path = CASES) -> list[dict[str, Any]]:
    """development＋validation 已確認的案件（evaluate.load_cases 的預設）；不讀 holdout、selection_pool。"""
    return evaluate.load_cases(path)


def reporter_text(case: dict[str, Any]) -> str:
    """只用報修人說的話，照順序接起來，再用 textnorm.normalize 正規化（半形、小寫、拿掉空白）。"""
    said = "\n".join(turn["text"] for turn in case["generation"]["conversation"] if turn["role"] == "reporter")
    return normalize(said).text


def truth_label(case: dict[str, Any]) -> str:
    """答案的等級；沒講影響（列在缺漏）的算 unknown。"""
    return case["ground_truth"]["fields"].get("impact_level") or "unknown"


# ---------- 模型 ----------

def make_model() -> Pipeline:
    """參數事先寫死（docs/01 第 7.2 節第 7 點），不看結果回頭調。向量化放在 Pipeline 裡，每一輪只用訓練資料建字典。"""
    return Pipeline([("tfidf", TfidfVectorizer(analyzer="char", ngram_range=(1, 3))),
                     ("clf", LogisticRegression(class_weight="balanced", max_iter=1000))])


def make_baseline() -> DummyClassifier:
    """對照組：一律猜訓練資料裡最多的那一級。"""
    return DummyClassifier(strategy="most_frequent")


def loo_predict(model: Any, texts: list[str], labels: list[str]) -> list[str]:
    """留一交叉驗證：每一筆都用「沒看過它」的模型預測（cross_val_predict）。"""
    return [str(label) for label in cross_val_predict(model, texts, labels, cv=LeaveOneOut())]


def fold_vocabularies(texts: list[str], labels: list[str]) -> list[set[str]]:
    """每一輪（第 i 輪拿第 i 筆當測試）的字典：用來確認字典只用那一輪的訓練資料。"""
    result = cross_validate(make_model(), texts, labels, cv=LeaveOneOut(), return_estimator=True)
    return [set(model.named_steps["tfidf"].vocabulary_) for model in result["estimator"]]


# ---------- 其他方法的預測 ----------

def rule_predictions(cases: list[dict[str, Any]]) -> tuple[list[str | None], list[float]]:
    """正式規則版（evaluate.replay）判的 impact_level，和每則訊息的處理毫秒。"""
    predictions, latencies = [], []
    for case in cases:
        draft, times, _, _ = evaluate.replay(case)
        predictions.append(draft.output_fields()["impact_level"])
        latencies += times
    return predictions, latencies


def latest_ai_result() -> tuple[Path, dict[str, Any]] | None:
    """組長在正式 Mac 跑的 Gemma 4 結果檔（evaluation/ 裡檔名有 _ai_ 的最新一份）。"""
    files = sorted(evaluate.OUTPUT_DIR.glob("*_ai_*.json")) if evaluate.OUTPUT_DIR.is_dir() else []
    return (files[-1], json.loads(files[-1].read_text(encoding="utf-8"))) if files else None


def gemma_predictions(ai_result: dict[str, Any], cases: list[dict[str, Any]]) -> list[str | None]:
    """
    Gemma 4 判的 impact_level。結果檔只記錯的欄位：errors 裡有 impact_level 就用它的 got；
    沒有就是答對（答案列為缺漏時，答對是留空）。
    """
    by_id = {item["case_id"]: item for item in ai_result["per_case"]}
    absent = [case["evaluation_case_id"] for case in cases if case["evaluation_case_id"] not in by_id]
    if absent:
        raise ValueError(f"Gemma 4 的結果檔沒有這些案件，不能比：{'、'.join(absent)}")
    predictions: list[str | None] = []
    for case in cases:
        errors = [e for e in by_id[case["evaluation_case_id"]]["errors"] if e["field"] == "impact_level"]
        if errors:
            predictions.append(errors[0]["got"])
        elif "impact_level" in (case["ground_truth"].get("missing_fields") or []):
            predictions.append(None)
        else:
            predictions.append(case["ground_truth"]["fields"].get("impact_level"))
    return predictions


# ---------- 評分 ----------

def score(cases: list[dict[str, Any]], predicted: list[str | None]) -> dict[str, Any]:
    """四種方法都用這一套：欄位 F1（evaluate.FieldScore）、accuracy、各級 recall、混淆矩陣、unknown 硬填率。"""
    field = evaluate.FieldScore()
    for case, guess in zip(cases, predicted, strict=True):
        field.add({"impact_level": case["ground_truth"]["fields"].get("impact_level")}, {"impact_level": guess},
                  None, case["ground_truth"].get("missing_fields") or [])
    truths = [truth_label(case) for case in cases]
    guesses = [guess or "unknown" for guess in predicted]
    labels = [level for level in LEVELS if level in truths or level in guesses]
    confusion = {t: {g: 0 for g in labels} for t in labels}
    for t, g in zip(truths, guesses):
        confusion[t][g] += 1
    unknown = [g for t, g in zip(truths, guesses) if t == "unknown"]
    return {
        "field_f1": field.f1()["impact_level"],
        "accuracy": sum(t == g for t, g in zip(truths, guesses)) / len(truths) if truths else None,
        "recall": {t: (confusion[t][t] / sum(confusion[t].values()) if sum(confusion[t].values()) else None)
                   for t in labels},
        "support": {t: truths.count(t) for t in labels},
        "confusion": confusion,
        "unknown_filled_rate": sum(g in SPECIFIC for g in unknown) / len(unknown) if unknown else None,
    }


def score_by_split(cases: list[dict[str, Any]],
                   predictions: dict[str, list[str | None] | None]) -> dict[str, dict[str, Any]]:
    """
    分 development、validation 各算一次：規則是看著 development 寫的，validation 才是「規則沒看過」的資料，
    報告要照實分開寫（同一套 score）。
    """
    result: dict[str, dict[str, Any]] = {}
    for split in sorted({case["split"] for case in cases}):
        index = [i for i, case in enumerate(cases) if case["split"] == split]
        subset = [cases[i] for i in index]
        result[split] = {"cases": len(index), **{
            name: score(subset, [guesses[i] for i in index]) if guesses is not None else None
            for name, guesses in predictions.items()}}
    return result


def _ms_summary(values: list[float]) -> dict[str, float | None]:
    return {"p50_ms": statistics.median(values) if values else None, "p95_ms": evaluate.p95(values)}


def _model_timing(texts: list[str], labels: list[str]) -> dict[str, Any]:
    """訓練一次（全部 40 筆）的時間，和每個案件預測的時間（只量速度，跟分數無關）。"""
    model = make_model()
    started = time.perf_counter()
    model.fit(texts, labels)
    train_ms = (time.perf_counter() - started) * 1000
    per_case = []
    for text in texts:
        started = time.perf_counter()
        model.predict([text])
        per_case.append((time.perf_counter() - started) * 1000)
    return {"unit": "每個案件", "train_ms": train_ms, "train_cases": len(texts), **_ms_summary(per_case),
            "machine": platform.platform()}


# ---------- 整份結果 ----------

def run(cases: list[dict[str, Any]], ai: tuple[Path, dict[str, Any]] | None = None) -> dict[str, Any]:
    texts = [reporter_text(case) for case in cases]
    labels = [truth_label(case) for case in cases]
    rule, rule_latencies = rule_predictions(cases)
    started = time.perf_counter()
    ml = loo_predict(make_model(), texts, labels)
    loo_ms = (time.perf_counter() - started) * 1000
    predictions: dict[str, list[str | None] | None] = {
        "rule": rule,
        "gemma": gemma_predictions(ai[1], cases) if ai else None,
        "ml": ml,
        "most_frequent": loo_predict(make_baseline(), texts, labels),
    }
    metrics = {name: score(cases, guesses) if guesses is not None else None for name, guesses in predictions.items()}
    gemma_latency = ai[1]["metrics"]["latency_ms"] if ai else None
    timing = {
        "rule": {"unit": "每則訊息", **_ms_summary(rule_latencies), "machine": platform.platform()},
        "gemma": ({"unit": "每個案件", "p50_ms": gemma_latency["p50"], "p95_ms": gemma_latency["p95"],
                   "machine": ai[1]["versions"].get("machine")} if ai else None),
        "ml": {**_model_timing(texts, labels), "loo_total_ms": loo_ms},
    }
    per_case = [{"case_id": case["evaluation_case_id"], "split": case["split"], "truth": labels[i],
                 **{name: guesses[i] for name, guesses in predictions.items() if guesses is not None}}
                for i, case in enumerate(cases)]
    return {
        "method": "ml_impact",
        "field": "impact_level",
        "cases": len(cases),
        "splits": sorted({case["split"] for case in cases}),
        "reviewed_only": True,
        "metrics": metrics,
        "metrics_by_split": score_by_split(cases, predictions),
        "timing": timing,
        "per_case": per_case,
        "versions": {"experiment": EXPERIMENT_VERSION, "model": MODEL_DESCRIPTION,
                     "scikit_learn": sklearn.__version__, "numpy": numpy.__version__, "rule": RULE_VERSION,
                     "dataset": evaluate.RELEASE_ID, "git_commit": evaluate._git_commit(),
                     "python": platform.python_version(), "machine": platform.platform(),
                     "gemma_result": ai[0].name if ai else None,
                     "gemma_model": ai[1]["versions"].get("model") if ai else None},
        "definitions": DEFINITIONS,
        "limitations": LIMITATIONS,
        "conclusion": _conclusion(metrics, timing),
    }


def _conclusion(metrics: dict[str, Any], timing: dict[str, Any]) -> str:
    f1 = {name: (f"{m['field_f1']:.3f}" if m and m["field_f1"] is not None else "—") for name, m in metrics.items()}
    return (f"正式流程照舊採用規則版（docs/11 第 8 節；API 和頁面不接任何模型）。影響程度的欄位 F1："
            f"規則版 {f1['rule']}、Gemma 4 {f1['gemma']}、機器學習 {f1['ml']}、一律猜最多的那一級 {f1['most_frequent']}。"
            f"機器學習每個案件預測約 {timing['ml']['p50_ms']:.1f} 毫秒、不用人寫規則，但只有 40 筆、每一輪只用 39 筆訓練；"
            "規則是看著這批資料寫的，分數偏樂觀。這些取捨照實記錄，不改正式流程。")


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.1%}"


def print_table(result: dict[str, Any]) -> None:
    """終端機印比較表（只印彙總數字，不印個別案件）。"""
    labels = [level for level in LEVELS if level in result["metrics"]["rule"]["recall"]]
    print(f"影響程度：{result['cases']} 筆（{'＋'.join(result['splits'])}），留一交叉驗證")
    print("方法 | 欄位 F1 | accuracy | " + " | ".join(f"recall {label}" for label in labels) + " | unknown 硬填")
    for name, title in METHODS.items():
        m = result["metrics"][name]
        if m is None:
            print(f"{title} | 沒有 Gemma 4 的結果檔")
            continue
        recalls = " | ".join(_pct(m["recall"].get(label)) for label in labels)
        print(f"{title} | {m['field_f1']:.3f} | {_pct(m['accuracy'])} | {recalls} | {_pct(m['unknown_filled_rate'])}")
    t = result["timing"]
    print(f"處理時間：規則版每則訊息 p50 {t['rule']['p50_ms']:.2f} ms；機器學習訓練 40 筆 {t['ml']['train_ms']:.0f} ms、"
          f"每個案件 p50 {t['ml']['p50_ms']:.2f} ms" +
          (f"；Gemma 4 每個案件 p50 {t['gemma']['p50_ms'] / 1000:.1f} 秒（正式 Mac）" if t["gemma"] else ""))


def main() -> int:
    cases = load()
    if not cases:
        print("沒有可以比的資料：development、validation 還沒有已確認的案件")
        return 1
    result = run(cases, latest_ai_result())
    evaluate.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    path = evaluate.OUTPUT_DIR / f"{stamp}_ml_impact_{'_'.join(result['splits'])}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print_table(result)
    print(f"已存到 {path.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
