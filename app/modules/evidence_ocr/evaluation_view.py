"""
M2 評估頁要顯示的內容（docs/02 第 8 節第 3 點；組長 10/11 同意第 7 步先做）。

這個檔案只做一件事：讀「已保存的評估結果」，整理成頁面好顯示的樣子。頁面本身在 pages.py、範本是 evaluation.html。

資料從哪裡來（組長 10/11）：
    只讀 evaluation.py --publish 存下來、跟程式一起提交的 reports/<split>/metrics.json。
    - 不自己跑評估（不呼叫 OCR）、不碰資料庫：頁面打開很快，而且看到的數字跟 REPORT.md、PR 上的一模一樣。
    - 不讀 runtime/ 底下本機跑出來的逐張結果（那是各自電腦上的暫存，不一定跟提交的版本一致）。

holdout 怎麼擋（組長 10/11：holdout 的照片、答案與逐題內容，後端也不能回傳）：
    - 資料組寫死只有 development、validation（OPEN_SPLITS）。網址帶別的值一律當作找不到，
      檔案路徑是從白名單組出來的，不會用網址上的字串去組路徑。
    - 失敗案例的原圖：只在「該資料組已保存結果的失敗清單」裡的照片才開放，再用 evaluation.load_split
      找檔案。load_split 先用文字篩 split，holdout 那幾行連解析都不做。

分數是「模型原始結果」：人工覆核修正過的值不算進來（契約第 9 節），頁面上會註明。
例外是用標註答案當輸入的欄（人工框選，第 6 步 #80）：每一欄都標來源，這種欄不算模型原始成績、不判定達標；
報告裡附的註記（status_note、manual_screen_fallbacks）照原文顯示（組長 10/11 審 #82）。
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from app.modules.evidence_ocr import evaluation

# 已保存結果的資料夾（evaluation.py --publish 的輸出位置）；測試會換成暫存資料夾
REPORTS_DIR = evaluation.PUBLISH_DIR

# 評估頁開放的資料組（順序就是頁面上分頁的順序）。holdout 不在這裡：正式分數由組長跑、寫在 REPORT.md
OPEN_SPLITS = ("validation", "development")
SPLIT_LABELS = {"validation": "驗證組 validation", "development": "開發組 development"}

# 頁面上預設看哪個方法、跟哪個方法對照
DEFAULT_METHOD = "improved"
DEFAULT_COMPARE = "baseline"

# 用標註答案當輸入的方法（第 6 步 #80 的人工框選：螢幕四角取自標註答案，模擬「使用者手動框對了」）。
# 這種成績不是模型原始成績，不用來判定達標（組長 10/11 審 #82 第 1 點）
MANUAL_INPUT_METHODS = {"improved_manual_screen"}
MODEL_SOURCE = "模型原始結果"
MANUAL_INPUT_SOURCE = "人工框選輸入：用標註答案的螢幕四角當輸入，不算模型原始成績，不用來判定達標"
# 評估程式（evaluation.METHOD_LABELS）還沒有名稱的方法：先在這裡補中文名稱（#80 合併後評估程式也會有）
EXTRA_METHOD_LABELS = {"improved_manual_screen": "改良版（人工框選螢幕）"}

# 主要指標：(代號, 名稱, 契約門檻的寫法)。門檻數值用 evaluation.TARGETS，兩邊不會各寫一份而對不上
CONTRACT_ROWS = [
    ("alarm_accuracy", "警報碼正確率", "≥ 90%"),
    ("cer_whole", "CER（完整文字，主要）", "≤ 12%"),
    ("reading_accuracy", "數值＋單位正確率", "≥ 85%"),
    ("unreadable_recall", "不可讀照片召回率（該擋的有擋下）", "≥ 90%"),
    ("unreadable_precision", "不可讀照片精確率（擋下的真的不可讀）", "≥ 80%"),
    ("high_confidence_error_rate", "高信心錯誤率", "≤ 5%"),
]
# 數字越小越好的指標（判斷有沒有達到契約門檻時方向相反）
LOWER_IS_BETTER = {"cer_whole", "high_confidence_error_rate"}

# 輔助指標（沒有契約門檻，用來看「拒答了多少」「擋錯了多少」）：(名稱, 從 metrics 取值的路徑)
EXTRA_ROWS = [
    # E 點（組長 10/11）：Tesseract 原文 CER，跟完整文字 CER 同一套正規化、同一份答案、同一組照片分母，
    # 用來看點陣模板重辨識前後差多少。E 點之前產生的舊報告沒有這個欄位（見 OPTIONAL_KEYS）
    ("CER（Tesseract 原文，對照）", ("cer_tesseract",)),
    ("CER（逐行，對照）", ("cer_line",)),
    ("有輸出的比例（警報碼）", ("output_rate", "alarm_code")),
    ("有輸出的比例（讀值）", ("output_rate", "readings")),
    ("可讀照片被誤拒的比例", ("readable_false_reject_rate",)),
]

# 後來才加進評估報告的指標：舊報告沒有這個鍵時，格子寫「—」並說明原因，不當成算不出來
OPTIONAL_KEYS = {"cer_tesseract": "舊報告沒有這個欄位"}

# 品質狀態的顯示順序和中文
QUALITY_STATUSES = ("readable", "needs_recapture", "unrelated")
QUALITY_LABELS = {"readable": "可讀", "needs_recapture": "需重拍", "unrelated": "非設備畫面"}

# 照片種類的中文（labels.jsonl 的 kind）
KIND_LABELS = {"clean_generated": "合成畫面", "phone_recapture": "手機實拍", "negative": "負例"}


class NotOpen(Exception):
    """網址帶的資料組、方法不在開放範圍內：頁面一律當作找不到（404），不說明原因，避免透露有哪些資料。"""


@dataclass
class Choice:
    """頁面上這次選了什麼。"""
    split: str
    method: str
    compare: str


# ---------------------------------------------------------------------------
# 讀已保存的結果
# ---------------------------------------------------------------------------

def check_split(split: str) -> str:
    """資料組只接受白名單；holdout、亂寫的、想跳資料夾的（../）都當作找不到。"""
    if split not in OPEN_SPLITS:
        raise NotOpen(split)
    return split


def load_saved(split: str) -> dict[str, Any] | None:
    """讀某個資料組已保存的結果；還沒產生過就回 None（頁面會教怎麼產生）。"""
    path = REPORTS_DIR / check_split(split) / "metrics.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def choose(saved: dict[str, Any] | None, split: str, method: str | None, compare: str | None) -> Choice:
    """
    決定要看哪個方法、跟哪個方法對照。沒指定就用預設；指定了檔案裡沒有的方法 → 找不到。
    方法清單照檔案裡實際有的列（之後評估程式多一個方法，頁面不用改）。
    """
    methods = list(saved["methods"]) if saved else []
    method = method or (DEFAULT_METHOD if DEFAULT_METHOD in methods else (methods[0] if methods else ""))
    compare = compare or DEFAULT_COMPARE
    if saved and (method not in methods or (compare != "none" and compare not in methods)):
        raise NotOpen(method)
    return Choice(split=split, method=method, compare=compare)


# ---------------------------------------------------------------------------
# 整理成頁面要的樣子
# ---------------------------------------------------------------------------

def method_label(name: str) -> str:
    return evaluation.METHOD_LABELS.get(name) or EXTRA_METHOD_LABELS.get(name, name)


def is_manual_input(name: str) -> bool:
    """這一欄是不是用標註答案當輸入跑出來的（不是模型原始成績）。"""
    return name in MANUAL_INPUT_METHODS


def column(saved: dict[str, Any], name: str) -> dict[str, Any]:
    """
    指標表的一欄：方法名稱、版本、來源（模型原始結果或人工輸入），以及報告裡附的註記原文。
    註記照 JSON 原文顯示，不改寫（組長 10/11 審 #82 第 2 點）：
      status_note                    這一欄的結果狀態（例如「修正前的結果，待更新」）
      manual_screen_fallbacks(_note) 人工框選被座標檢查擋下、改用自動找螢幕的照片，以及原因
    """
    result = saved["methods"][name]
    manual = is_manual_input(name)
    return {
        "key": name, "label": method_label(name), "model_version": result["model_version"],
        "manual": manual, "source": MANUAL_INPUT_SOURCE if manual else MODEL_SOURCE,
        "status_note": result.get("status_note"),
        "fallbacks": result.get("manual_screen_fallbacks") or [],
        "fallbacks_note": result.get("manual_screen_fallbacks_note"),
    }


def format_rate(item: dict[str, Any] | None) -> dict[str, str]:
    """把一個比例整理成「45.5%」和「5/11」兩段（CER 的分子分母是字數）。"""
    if not item or item.get("rate") is None:
        return {"rate": "—", "detail": ""}
    if "successes" in item:
        detail = f"{item['successes']}/{item['total']}"
    else:
        detail = f"{item['errors']}/{item['chars']} 字"
    return {"rate": f"{item['rate'] * 100:.1f}%", "detail": detail}


def meets_target(key: str, item: dict[str, Any] | None) -> bool | None:
    """有沒有達到契約門檻；算不出來回 None。"""
    if not item or item.get("rate") is None:
        return None
    target = evaluation.TARGETS[key]
    return item["rate"] <= target if key in LOWER_IS_BETTER else item["rate"] >= target


def _dig(metrics: dict[str, Any], path: tuple[str, ...]) -> Any:
    for key in path:
        metrics = metrics.get(key) if isinstance(metrics, dict) else None
    return metrics


def _extra_cell(metrics: dict[str, Any], path: tuple[str, ...]) -> dict[str, str]:
    """輔助指標的一格；舊報告沒有這個指標時，說明是「舊報告沒有」，跟「算不出來」分開。"""
    if path[0] in OPTIONAL_KEYS and path[0] not in metrics:
        return {"rate": "—", "detail": OPTIONAL_KEYS[path[0]]}
    return format_rate(_dig(metrics, path))


def metric_rows(saved: dict[str, Any], names: list[str]) -> dict[str, list[dict[str, Any]]]:
    """
    指標表：每一列是一個指標，每一欄是一個方法。
    「達標」只看第一個方法（目前選的那個），而且只是開發參考：契約門檻以 holdout 的正式結果為準。
    第一個方法是人工輸入（例如人工框選）時不判定達標：那是用答案當輸入的成績，不是模型能力。
    meets 的值：met 達標、missed 未達、none 算不出來、skipped 不判定（人工輸入）。
    """
    metrics = {name: saved["methods"][name]["metrics"] for name in names}
    judge = not is_manual_input(names[0])

    def verdict(key: str) -> str:
        if not judge:
            return "skipped"
        result = meets_target(key, metrics[names[0]].get(key))
        return "none" if result is None else ("met" if result else "missed")

    contract = [{
        "label": label, "target": target,
        "cells": [format_rate(metrics[name].get(key)) for name in names],
        "meets": verdict(key),
    } for key, label, target in CONTRACT_ROWS]
    extra = [{"label": label, "cells": [_extra_cell(metrics[name], path) for name in names]}
             for label, path in EXTRA_ROWS]
    latency = [{"label": "單張處理時間 p95（毫秒）", "target": "≤ 5000（Mac）",
                "cells": [{"rate": str(metrics[name]["latency_ms"]["p95"]), "detail": "非 Mac，只供參考"}
                          for name in names]}]
    return {"contract": contract, "extra": extra, "latency": latency}


def quality_matrix(metrics: dict[str, Any]) -> dict[str, Any]:
    """
    品質拒絕矩陣：列是答案（人工標的品質狀態），欄是系統判的。
    檔案裡存的是「readable → needs_recapture」這種字串當鍵，這裡拆回二維表。
    """
    counts: dict[tuple[str, str], int] = {}
    for key, count in metrics.get("quality_matrix", {}).items():
        truth, _, output = key.partition(" → ")
        counts[(truth, output)] = count
    return {
        "statuses": [{"key": s, "label": QUALITY_LABELS[s]} for s in QUALITY_STATUSES],
        "rows": [{"truth": QUALITY_LABELS[truth],
                  "cells": [{"count": counts.get((truth, output), 0), "correct": truth == output}
                            for output in QUALITY_STATUSES]}
                 for truth in QUALITY_STATUSES],
    }


def failure_cases(saved: dict[str, Any], method: str) -> list[dict[str, Any]]:
    """認錯的照片：檔案裡存的原因、警示原樣列出，加上中文的狀態和種類。"""
    return [{
        **failure,
        "kind_label": KIND_LABELS.get(failure.get("kind"), failure.get("kind")),
        "truth_label": QUALITY_LABELS.get(failure.get("truth_status"), failure.get("truth_status")),
        "output_label": QUALITY_LABELS.get(failure.get("output_status"), failure.get("output_status")),
    } for failure in saved["methods"][method]["failures"]]


def page_context(split: str | None, method: str | None, compare: str | None) -> dict[str, Any]:
    """評估頁範本要的全部內容。網址帶的值不在開放範圍內 → NotOpen（頁面回 404）。"""
    split = check_split(split or OPEN_SPLITS[0])
    saved = load_saved(split)
    choice = choose(saved, split, method, compare)
    context: dict[str, Any] = {
        "choice": choice,
        "splits": [{"key": s, "label": SPLIT_LABELS[s]} for s in OPEN_SPLITS],
        "saved": saved is not None,
        "publish_command": f"python -m app.modules.evidence_ocr.evaluation --split {split} --publish",
    }
    if saved is None:
        return context
    names = [choice.method] + ([choice.compare] if choice.compare not in ("none", choice.method) else [])
    context.update({
        "images": saved["images"],
        "run": saved["run"],
        "methods": [{"key": name, "label": method_label(name)} for name in saved["methods"]],
        "columns": [column(saved, name) for name in names],
        "main_is_manual": is_manual_input(choice.method),
        "rows": metric_rows(saved, names),
        "matrix": quality_matrix(saved["methods"][choice.method]["metrics"]),
        "failures": failure_cases(saved, choice.method),
        "all_versions": [{"label": method_label(name), "model_version": result["model_version"],
                          "manual": is_manual_input(name)}
                         for name, result in saved["methods"].items()],
    })
    return context


# ---------------------------------------------------------------------------
# 失敗案例的原圖
# ---------------------------------------------------------------------------

def failure_image(split: str, image_id: str) -> np.ndarray:
    """
    失敗案例的原圖像素（依 EXIF 轉正，跟評估時讀到的一樣）。
    只開放「這個資料組已保存結果裡、任一方法認錯的照片」；其他一律 NotOpen。
    """
    saved = load_saved(check_split(split))
    failed = {f["image_id"] for result in (saved or {}).get("methods", {}).values() for f in result["failures"]}
    if image_id not in failed:
        raise NotOpen(image_id)
    row = next((row for row in evaluation.load_split(split) if row["image_id"] == image_id), None)
    if row is None:
        raise NotOpen(image_id)
    return evaluation.image_pixels(row)
