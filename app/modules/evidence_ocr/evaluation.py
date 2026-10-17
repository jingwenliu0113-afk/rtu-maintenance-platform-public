"""
M2 評估程式：baseline 和改良版用「同一批照片」跑，計算契約第 9 節的指標並比較（docs/02 第 7.2 節第 5 點、第 9 節、第 11 節）。

怎麼跑（Windows 命令提示字元；Mac 把 \\ 換成 /）：

    python -m app.modules.evidence_ocr.evaluation --split development
    python -m app.modules.evidence_ocr.evaluation --split validation
    python -m app.modules.evidence_ocr.evaluation --split validation --engine paddle     （改良版用 Paddle，要在 Paddle 伺服器環境）

    改良版的讀字引擎只看 --engine（不帶就是 Tesseract，跟以前一樣，重現的是已提交的 Tesseract 報告），不看 RTU_OCR_ENGINE：
    產品 2026-10-17 起預設 Paddle，但這支工具的報告、門檻、Tesseract 原文 CER 都要對應同一個引擎（組長複查 #114）。
    baseline 一律是原圖 Tesseract。選了 Paddle 卻有照片因 Paddle 出錯改走 Tesseract（+fallback），直接停下，不把 Tesseract 的結果記成 Paddle。

    結果會印在畫面上，並存成 runtime\\m2_evaluation\\<split>_<時間>\\ 底下的 report.md（給人看）和 report.json（逐張輸出）。
    runtime\\ 只留在自己電腦（.gitignore 擋整個 /runtime/）。

    要提交的開發組、驗證組報告（組長 10/9）：加 --publish，另外存一份到 app\\modules\\evidence_ocr\\reports\\<split>\\
    的 report.md 和 metrics.json（只有彙總數字、失敗案例和版本，不含逐張讀到的文字）。holdout 不能 --publish，只留本機。

鎖定測試組（holdout）的規則（docs/02 第 6.2 節、第 9 節）：
    - 只能在最後由組長正式評分時跑：要多加 --final-holdout，否則直接拒絕。
    - 跑過之後，不能再回頭改規則、參數或門檻。
    - 讀資料時，先用「文字」挑出指定 split 的那幾行，才解析成 JSON；別的 split 的內容（包括 holdout）完全不會被讀進程式。

指標的定義（契約第 9 節；契約沒寫清楚的地方，在這裡寫明算法，並在報告上註明）：

    alarm_accuracy        可讀、而且答案有警報碼的照片中，輸出的警報碼完全一樣的比例。輸出 null（不敢填）也算沒答對。
    cer_whole             字元錯誤率（主要，完整文字計分；組長 10/9 指示）：整段輸出文字跟整段答案直接算編輯距離
                          ÷ 答案字數（可讀照片加總）。多讀出來的雜字、漏讀、閱讀順序不同，都會被扣分。
                          輸出文字是 recognized_text（完整全文，含點陣重辨識的貢獻；組長 10/10 第 E 點）。
    cer_tesseract         Tesseract 原文 CER（對照）：算法、答案、正規化、分母都跟 cer_whole 一樣，只是輸出文字換成
                          tesseract_text。可讀照片被誤拒時兩種都留在分母：讀字前被擋＝空字串、讀字後被擋＝保留的全文。
                          主引擎是 Paddle（--engine paddle）時沒有 Tesseract 原文：整項「不適用」（null，寫明原因），
                          不當成空字串算；要看 Tesseract 原文就另外用 --engine tesseract 跑。是不是 Paddle 看方法的版本
                          （model_version），不看有沒有讀出文字：Paddle 在讀字前就擋下的照片也算 Paddle。
    cer_line              字元錯誤率（對照，10/9 以前是主要）：答案的每一行，到輸出文字裡找「最像的一段」，
                          算要改幾個字（子字串編輯距離），加總後 ÷ 答案總字數。不受左右兩欄閱讀順序影響，
                          但輸出多讀出來的雜字不扣分，所以會偏低；只留著對照。
    reading_accuracy      可讀照片的每一個答案讀值，名稱、數值、單位全對才算對；沒輸出算沒對。另外列出「輸出了但錯」的筆數。
                          正確率的分母一律是「應該有的值」全部（組長 10/9：不能靠拒答讓數字變好看）。
    output_rate           有輸出的比例：應該有警報碼的照片中，有輸出警報碼（不管對錯）的比例；讀值同理。
                          跟正確率一起看，才知道「沒答對」是拒答還是答錯。
    readable_false_reject_rate
                          可讀照片被誤拒的比例：答案是 readable，系統卻判成 needs_recapture 或 unrelated 的比例。
    unreadable_recall     應重拍或無關的照片中，系統判成不是 readable 的比例（擋得夠不夠多）。
    unreadable_precision  系統判成不是 readable 的照片中，真的應重拍或無關的比例（有沒有擋錯好照片）。
    high_confidence_error_rate
                          「警報碼錯誤但沒有被標示」的照片 ÷ 全部照片。
                          錯誤 = 輸出了警報碼（不是 null）但跟答案不同（負例上輸出任何警報碼都算錯）；
                          有標示 = 信封 status 是 needs_review（要重拍、非設備畫面、或有欄位沒輸出）。
                          注意：API 對「還沒人工覆核」的結果，needs_human_review 一律是 true（docs/02 第 5.5 節），
                          如果拿它當「有標示」，兩個方法都會是 0%，沒有比較意義，所以這裡用 status。
                          baseline 沒有拒答，status 一律是 success，所以它讀錯的警報碼全部算進來。
    relative_improvement  警報碼正確率或 CER（完整文字 cer_whole）至少一項相對改善 ≥ 10%，另一項不能變差超過 2 個百分點。
    latency               每張的 processing_ms（方法自己量的時間，不含讀檔、解碼）。第一張先「暖機」跑一次，不算進 p95，
                          另外列出（契約第 12 節：首次載入時間要另外報告）。在 Windows 量的只能參考，正式數字要在 Mac 量。

注意：這裡只算「模型原始結果」，人工覆核後的值不會進來，符合契約第 9 節「人工修正後的結果不得計入模型辨識指標」。
「人工覆核後的資料品質」要另外從覆核紀錄算（docs/02 第 9 節要求兩者分開報），目前資料集沒有覆核紀錄，報告上會註明。
"""

import argparse
import json
import math
import os
import statistics
import sys
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import numpy as np

from app.modules.evidence_ocr import baseline, improved, ocr_engine, screen
from app.modules.evidence_ocr.image_files import check_image

ROOT = Path(__file__).resolve().parents[3]
RELEASE_DIR = ROOT / "data_factory" / "releases" / "draft-v001" / "m2"
LABELS_FILE = RELEASE_DIR / "labels.jsonl"
OUTPUT_DIR = ROOT / "runtime" / "m2_evaluation"
# 要提交的報告（只有 development、validation，而且只有改良版用 Tesseract 跑的）
PUBLISH_DIR = Path(__file__).resolve().parent / "reports"
PUBLISH_TESSERACT_ONLY = "--publish 只收 Tesseract 的報告：已提交的 reports/<split>/ 是 Tesseract 的，Paddle 的結果只留在本機"

SPLITS = ("development", "validation", "holdout")
# 契約第 9 節的最低門檻（報告上標「是否達標」用）
TARGETS = {"alarm_accuracy": 0.90, "cer_whole": 0.12, "reading_accuracy": 0.85, "unreadable_recall": 0.90,
           "unreadable_precision": 0.80, "high_confidence_error_rate": 0.05, "latency_p95_ms": 5000}
# 相對改善的規則
MIN_RELATIVE_IMPROVEMENT = 0.10
MAX_OTHER_DROP = 0.02

# 改良版的讀字引擎（--engine）：不帶就是 Tesseract（跟以前一樣）；不看 RTU_OCR_ENGINE（見檔案開頭）
ENGINES = ("tesseract", "paddle")
DEFAULT_ENGINE = "tesseract"

MethodRunner = Callable[[np.ndarray], Any]


@contextmanager
def using_engine(engine: str) -> Iterator[None]:
    """
    這段期間改良版用指定的讀字引擎（設 RTU_OCR_ENGINE，結束後還原）。
    跑方法的函式（run_improved_method 等）照樣跟著環境變數走：acceptance 也共用它們，由每個方法自己切引擎。
    """
    if engine not in ENGINES:
        raise ValueError(f"讀字引擎只能是 {'、'.join(ENGINES)}")
    before = os.environ.get(improved.OCR_ENGINE_ENV)
    os.environ[improved.OCR_ENGINE_ENV] = engine
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(improved.OCR_ENGINE_ENV, None)
        else:
            os.environ[improved.OCR_ENGINE_ENV] = before


def thresholds_file(engine: str) -> Path:
    """這個讀字引擎的改良版用哪個信心門檻檔（跟 improved 裡 Tesseract／Paddle 兩條管線讀的一樣）。"""
    return improved.PADDLE_THRESHOLDS_FILE if engine == "paddle" else improved.THRESHOLDS_FILE


# ===========================================================================
# 一、讀資料（先用文字篩 split，再解析）
# ===========================================================================

def load_split(split: str, *, labels_file: Path = LABELS_FILE, final_holdout: bool = False) -> list[dict[str, Any]]:
    """
    讀 labels.jsonl 裡某一個 split 的照片。

    為什麼「先用文字篩、再解析 JSON」：解析整個檔案就等於把 holdout 的答案讀進記憶體了。
    先比對每一行有沒有 '"split": "<名稱>"' 這段文字，不是的那一行連解析都不做，holdout 的內容完全不會進到程式裡。
    解析後再確認一次 split 欄位，避免某一行碰巧在別的欄位裡出現這段文字。
    """
    if split not in SPLITS:
        raise ValueError(f"split 只能是 {', '.join(SPLITS)}")
    if split == "holdout" and not final_holdout:
        raise ValueError("holdout 只在最後由組長正式評分時跑（要加 --final-holdout）；"
                         "調整規則、參數、門檻只能看 development 和 validation（docs/02 第 6.2、9 節）")
    marker = f'"split": "{split}"'
    rows = []
    with labels_file.open(encoding="utf-8") as file:
        for line in file:
            if marker not in line:
                continue
            row = json.loads(line)
            if row["split"] == split:
                rows.append(row)
    return rows


def image_pixels(row: dict[str, Any], release_dir: Path = RELEASE_DIR) -> np.ndarray:
    """讀一張照片並解碼（跟上傳時一樣用 check_image，會依 EXIF 轉正）。"""
    return check_image((release_dir / row["file_path"]).read_bytes()).pixels


# ===========================================================================
# 二、比對用的小工具
# ===========================================================================

def normalize(text: str | None) -> str:
    """比對前的正規化：轉大寫、連續空白變一個（跟 parsing.normalize_text 一樣，不做改字）。"""
    return " ".join((text or "").upper().split())


def edit_distance(reference: str, hypothesis: str) -> int:
    """
    編輯距離（Levenshtein）：把 hypothesis 改成 reference，最少要「新增、刪除、替換」幾個字。
    用動態規劃，一列一列算，只留上一列（記憶體 O(字數)）。
    """
    previous = list(range(len(hypothesis) + 1))
    for i, ref_char in enumerate(reference, start=1):
        current = [i]
        for j, hyp_char in enumerate(hypothesis, start=1):
            current.append(min(previous[j] + 1,                     # reference 多一個字（漏讀）
                               current[j - 1] + 1,                  # hypothesis 多一個字（多讀）
                               previous[j - 1] + (ref_char != hyp_char)))   # 替換（一樣就不用改）
        previous = current
    return previous[-1]


def substring_distance(reference: str, text: str) -> int:
    """
    子字串編輯距離（Sellers 演算法）：reference 跟「text 裡最像的那一段」差幾個字。
    跟編輯距離只差一個地方：第一列全部是 0（可以從 text 的任何位置開始比），最後取最後一列的最小值（可以在任何位置結束）。
    """
    if not reference:
        return 0
    previous = [0] * (len(text) + 1)
    for i, ref_char in enumerate(reference, start=1):
        current = [i]
        for j, text_char in enumerate(text, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ref_char != text_char)))
        previous = current
    return min(previous)


def alarm_of(code: Any) -> str | None:
    """警報碼比對前的正規化：去空白、轉大寫；空的當成沒有。"""
    text = str(code).strip().upper() if code is not None else ""
    return text or None


def reading_outcomes(truth_readings: list[dict[str, Any]], output_readings: list[dict[str, Any]]) -> list[str]:
    """
    每一個答案讀值的結果："correct"（名稱、數值、單位全對）、"wrong"（有輸出但數值或單位錯）、"missed"（沒輸出）。
    照名稱一對一配對；數值用 math.isclose 比（5 和 5.0 相同，12.4 和 12.5 不同）。
    """
    used: set[int] = set()
    results = []
    for truth in truth_readings:
        index = next((k for k, reading in enumerate(output_readings)
                      if k not in used and reading.get("name") == truth["name"]), None)
        if index is None:
            results.append("missed")
            continue
        used.add(index)
        reading = output_readings[index]
        value = reading.get("value")
        same_value = isinstance(value, (int, float)) and math.isclose(value, truth["value"], abs_tol=1e-9)
        results.append("correct" if same_value and reading.get("unit") == truth["unit"] else "wrong")
    return results


def percentile_nearest_rank(values: list[float], percent: float) -> float | None:
    """
    最近排名法的百分位數（p95：排序後第 ceil(0.95 × n) 個）。不內插，小樣本時結果是真的量到的某一張。
    沒有資料時回傳 None（寫成 JSON 是 null）：NaN 不是合法 JSON，評估頁讀不了（組長 10/10）。
    """
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(1, math.ceil(percent / 100 * len(ordered))) - 1]


def wilson_interval(successes: int, total: int, z: float = 1.959964) -> list[float | None]:
    """
    比例的 Wilson 95% 信賴區間。樣本少（例如 5 張裡對 4 張）時，一般的「p ± 1.96×標準誤」會超出 0～1，Wilson 不會。
    分母是 0（例如沒有任何照片被拒絕時的「不可讀精確率」）算不出區間，回傳 [None, None]（JSON 的 null），不用 NaN。
    """
    if total == 0:
        return [None, None]
    p = successes / total
    denominator = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]


# ===========================================================================
# 三、跑方法
# ===========================================================================

@dataclass
class MethodOutput:
    """一個方法對一張照片的輸出（評估只看這些）。"""
    data: dict[str, Any]
    status: str                 # 信封 status：baseline 一律 success；改良版 success 或 needs_review
    processing_ms: int
    model_version: str
    warnings: list[str]


def run_baseline_method(pixels: np.ndarray) -> MethodOutput:
    result = baseline.run_baseline(pixels, evidence_id="(evaluation)", sha256="(evaluation)")
    return MethodOutput(result.data, "success", result.processing_ms, result.model_version, result.warnings)


def run_improved_method(pixels: np.ndarray) -> MethodOutput:
    result = improved.run_improved(pixels, evidence_id="(evaluation)", sha256="(evaluation)")
    return MethodOutput(result.data, result.status, result.processing_ms, result.model_version, result.warnings)


def run_improved_without_thresholds(pixels: np.ndarray) -> MethodOutput:
    """改良版但不套信心門檻（消融對照：看門檻擋掉了多少對的、多少錯的）。格式檢查、品質檢查照樣做。"""
    result = improved.run_improved(pixels, evidence_id="(evaluation)", sha256="(evaluation)",
                                   thresholds=improved.NO_THRESHOLDS)
    return MethodOutput(result.data, result.status, result.processing_ms, result.model_version, result.warnings)


def run_improved_manual_screen(pixels: np.ndarray, row: dict[str, Any]) -> MethodOutput:
    """
    改良版，但螢幕用「標註的螢幕四個角」當人工框（第 6 步人工框選螢幕；組長 10/10：人工框選的成績另外列）。

    模擬「使用者在覆核頁手動框出螢幕、再重新辨識」：看螢幕框對了之後，品質檢查、轉正、OCR、門檻能讀到多少。
    標註沒有螢幕（非設備畫面，screen_region 是 null）的照片，使用者也框不出螢幕，所以照常自動找。
    這一欄用到了答案（標註的螢幕位置）當輸入，**不是模型自己的成績**，只能另外列、不能拿來宣稱達標。
    """
    region = (row.get("ground_truth") or {}).get("screen_region")
    quad = None
    if region:
        # 跟 API 同一套座標檢查：API 會擋下的框（例如螢幕轉超過 45 度，排序後連不成四邊形），使用者在畫面上也送不出，
        # 就照常自動找螢幕（validation NEG-018 曾因此除以零當掉）
        height, width = pixels.shape[:2]
        try:
            quad = screen.check_manual_region(region, width, height)
        except screen.ManualRegionError:
            quad = None
    result = improved.run_improved(pixels, evidence_id="(evaluation)", sha256="(evaluation)", screen_region=quad)
    return MethodOutput(result.data, result.status, result.processing_ms, result.model_version, result.warnings)


# 這個方法除了照片，還要那一張的標註（用標註的螢幕位置）；call_runner 看到這個標記就多傳一個 row
run_improved_manual_screen.uses_label = True


def call_runner(runner: MethodRunner, pixels: np.ndarray, row: dict[str, Any]) -> MethodOutput:
    """跑一個方法：大部分只要照片；標了 uses_label 的（人工框選螢幕）另外給那一張的標註。"""
    if getattr(runner, "uses_label", False):
        return runner(pixels, row)
    return runner(pixels)


def manual_screen_fallbacks(rows: list[dict[str, Any]], outputs: dict[str, MethodOutput]) -> list[str]:
    """
    人工框選那一欄裡，「標註有螢幕、但沒有用人工框」的照片（標註的框被座標檢查擋下，改用自動找螢幕）。
    組長 10/11：這些要明確標示，不能當成人工框選成功；標註本來就沒有螢幕的（非設備畫面）不算，那種本來就不框。
    """
    return [row["image_id"] for row in rows
            if (row.get("ground_truth") or {}).get("screen_region")
            and outputs[row["image_id"]].data.get("screen_source") != "manual"]


def manual_fallback_note(report: dict[str, Any]) -> str:
    """報告上「人工框選失敗、改用自動找螢幕」的說明（沒有人工框選那一欄就回空字串）。"""
    result = report["methods"].get("improved_manual_screen")
    if result is None:
        return ""
    fallbacks = result.get("manual_screen_fallbacks") or []
    listed = "、".join(fallbacks) if fallbacks else "（沒有）"
    return (f"- 人工框選那一欄裡，標註的框被座標檢查擋下、改用自動找螢幕的照片：{listed}。"
            "這些照片的結果是自動找螢幕的，不算人工框選成功。")


# 比較的設定（docs/02 第 7.2 節第 5 點：至少 raw baseline 和完整流程兩組；第三組是拿掉信心門檻的對照；
# 第四組是人工框選螢幕（第 6 步，成績另外列，不是模型原始成績）
METHODS: dict[str, MethodRunner] = {"baseline": run_baseline_method, "improved": run_improved_method,
                                    "improved_no_threshold": run_improved_without_thresholds,
                                    "improved_manual_screen": run_improved_manual_screen}
METHOD_LABELS = {"baseline": "baseline", "improved": "改良版", "improved_no_threshold": "改良版（未套門檻）",
                 "improved_manual_screen": "改良版（人工框選螢幕）"}


def run_method(rows: list[dict[str, Any]], runner: MethodRunner,
               load: Callable[[dict[str, Any]], np.ndarray] = image_pixels) -> tuple[dict[str, MethodOutput], dict]:
    """
    對每一張照片跑一個方法，回傳 (每張的輸出, 暖機資訊)。
    第一張先跑一次當暖機（不算進結果），讓「第一次載入」的時間不混進 p95（docs/02 第 12 節）。
    """
    outputs: dict[str, MethodOutput] = {}
    warmup: dict[str, Any] = {"image_id": None, "processing_ms": None}
    if rows:
        started = time.perf_counter()
        first = call_runner(runner, load(rows[0]), rows[0])
        warmup = {"image_id": rows[0]["image_id"], "processing_ms": first.processing_ms,
                  "wall_ms": round((time.perf_counter() - started) * 1000)}
    for row in rows:
        outputs[row["image_id"]] = call_runner(runner, load(row), row)
    return outputs, warmup


# ===========================================================================
# 四、契約第 9 節的指標
# ===========================================================================

def _ratio(successes: int, total: int) -> dict[str, Any]:
    return {"successes": successes, "total": total, "rate": round(successes / total, 4) if total else None,
            "ci95": wilson_interval(successes, total)}


def tesseract_text_of(data: dict[str, Any]) -> str:
    """
    Tesseract 原文 CER 用的文字（組長 10/10 第 E 點）：
      - 有 tesseract_text 就用它
      - 是 null 而且 text_source 也是 null：沒有保留任何文字（讀字前被擋、unrelated）→ 空字串（整段答案算錯）
      - 是 null 但有讀字（主引擎不是 Tesseract，例如 Paddle）：沒有 Tesseract 原文，直接報錯，不能當成空字串偷偷算。
        compute_metrics 會先用 missing_tesseract_text（看方法版本）檢查，主引擎是 Paddle 就把整項標「不適用」，不會呼叫到這裡。
    """
    if data["tesseract_text"] is not None:
        return data["tesseract_text"]
    if data["text_source"] is None:
        return ""
    raise ValueError(f"主引擎是 {data['text_source']['engine']}，沒有 tesseract_text：要另外跑 Tesseract 對照才能算原文 CER")


def missing_tesseract_text(result: MethodOutput) -> str | None:
    """
    這個方法這張照片的主引擎不是 Tesseract（沒有 Tesseract 原文）時，回主引擎（例如 paddleocr-3.7.0）；是 Tesseract 回 None。
    先看方法的版本（model_version 的引擎那一段），不只看有沒有讀出文字：Paddle 在讀字前就擋下的照片文字全空、
    text_source 也是 null，但它不是「Tesseract 讀到空字串」（組長複查 P3）。版本看不出來時，再看有讀字卻沒有 Tesseract 原文。
    """
    engine = next((part for part in (result.model_version or "").split("+") if part.startswith("paddleocr")), None)
    if engine is None and result.data["tesseract_text"] is None and result.data["text_source"] is not None:
        engine = result.data["text_source"]["engine"].split("+")[0]
    return engine


def compute_metrics(rows: list[dict[str, Any]], outputs: dict[str, MethodOutput]) -> dict[str, Any]:
    """算一個方法在這批照片上的指標（定義見檔案開頭）。"""
    readable = [r for r in rows if r["quality_status"] == "readable"]
    unreadable = [r for r in rows if r["quality_status"] != "readable"]
    with_alarm = [r for r in readable if alarm_of(r["ground_truth"].get("alarm_code"))]

    def out(row: dict[str, Any]) -> MethodOutput:
        return outputs[row["image_id"]]

    def alarm_wrong(row: dict[str, Any]) -> bool:
        code = alarm_of(out(row).data["alarm_code"])
        return code is not None and code != alarm_of(row["ground_truth"].get("alarm_code"))

    alarm_correct = sum(alarm_of(out(r).data["alarm_code"]) == alarm_of(r["ground_truth"]["alarm_code"])
                        for r in with_alarm)
    unflagged_errors = [r["image_id"] for r in rows if alarm_wrong(r) and out(r).status == "success"]

    # Tesseract 原文 CER：這個方法有任何一張照片的主引擎不是 Tesseract（Paddle；讀到字或讀字前就被擋都算），
    # 整項不適用，不拿空字串湊數。明確 Tesseract、baseline 被誤拒的照片照樣算空字串、留在分母
    other_engines = sorted({engine for r in rows if (engine := missing_tesseract_text(out(r)))})
    line_errors = line_chars = whole_errors = whole_chars = tesseract_errors = 0
    reading_counter: Counter = Counter()
    for r in readable:
        truth, data = r["ground_truth"], out(r).data
        # 兩種 CER 用同一個 normalize、同一份答案、同一組照片（所有答案可讀的照片，誤拒的也在）
        reference_text = normalize(truth["normalized_text"])
        text = normalize(data["recognized_text"])
        for region in truth["text_regions"]:
            reference = normalize(region["text"])
            line_errors += substring_distance(reference, text)
            line_chars += len(reference)
        whole_errors += edit_distance(reference_text, text)
        whole_chars += len(reference_text)
        if not other_engines:
            tesseract_errors += edit_distance(reference_text, normalize(tesseract_text_of(data)))
        reading_counter.update(reading_outcomes(truth["readings"], data["readings"]))
    reading_total = sum(reading_counter.values())

    alarm_outputs = sum(alarm_of(out(r).data["alarm_code"]) is not None for r in with_alarm)
    readable_rejected = sum(1 for r in readable if out(r).data["quality_status"] != "readable")

    rejected = [r for r in rows if out(r).data["quality_status"] != "readable"]
    caught = sum(1 for r in unreadable if out(r).data["quality_status"] != "readable")
    correctly_rejected = sum(1 for r in rejected if r["quality_status"] != "readable")
    times = [out(r).processing_ms for r in rows]

    return {
        "images": len(rows), "readable_images": len(readable), "unreadable_images": len(unreadable),
        "alarm_accuracy": _ratio(alarm_correct, len(with_alarm)),
        "alarm_wrong_outputs": sum(alarm_wrong(r) for r in rows),
        "cer_line": {"errors": line_errors, "chars": line_chars,
                     "rate": round(line_errors / line_chars, 4) if line_chars else None},
        "cer_whole": {"errors": whole_errors, "chars": whole_chars,
                      "rate": round(whole_errors / whole_chars, 4) if whole_chars else None},
        "cer_tesseract": ({"errors": None, "chars": whole_chars, "rate": None,
                           "not_applicable": f"主引擎是 {'、'.join(other_engines)}，沒有 Tesseract 原文（不當成空字串算）"}
                          if other_engines else
                          {"errors": tesseract_errors, "chars": whole_chars,
                           "rate": round(tesseract_errors / whole_chars, 4) if whole_chars else None}),
        "reading_accuracy": _ratio(reading_counter["correct"], reading_total),
        "reading_outcomes": {key: reading_counter[key] for key in ("correct", "wrong", "missed")},
        "output_rate": {"alarm_code": _ratio(alarm_outputs, len(with_alarm)),
                        "readings": _ratio(reading_counter["correct"] + reading_counter["wrong"], reading_total)},
        "readable_false_reject_rate": _ratio(readable_rejected, len(readable)),
        "unreadable_recall": _ratio(caught, len(unreadable)),
        "unreadable_precision": _ratio(correctly_rejected, len(rejected)),
        "high_confidence_error_rate": {**_ratio(len(unflagged_errors), len(rows)), "image_ids": unflagged_errors},
        "quality_matrix": dict(sorted(Counter(f"{r['quality_status']} → {out(r).data['quality_status']}"
                                              for r in rows).items())),
        "latency_ms": {"median": statistics.median(times) if times else None,
                       "p95": percentile_nearest_rank(times, 95), "max": max(times) if times else None},
    }


def relative_improvement(base: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """
    契約第 9 節「相對 baseline 改善」：警報碼正確率或 CER 至少一項相對改善 ≥ 10%，另一項不能變差超過 2 個百分點。
        警報碼正確率的相對改善 = (改良 − baseline) ÷ baseline（baseline 是 0 時無法算「相對」，記成 None，另外看絕對差）
        CER 的相對改善        = (baseline − 改良) ÷ baseline（用完整文字 CER；越低越好）
    """
    alarm_base, alarm_new = base["alarm_accuracy"]["rate"], new["alarm_accuracy"]["rate"]
    cer_base, cer_new = base["cer_whole"]["rate"], new["cer_whole"]["rate"]
    alarm_rel = (alarm_new - alarm_base) / alarm_base if alarm_base else None
    cer_rel = (cer_base - cer_new) / cer_base if cer_base else None
    alarm_ok = alarm_rel is not None and alarm_rel >= MIN_RELATIVE_IMPROVEMENT
    cer_ok = cer_rel is not None and cer_rel >= MIN_RELATIVE_IMPROVEMENT
    alarm_not_worse = alarm_base is None or alarm_new is None or alarm_new >= alarm_base - MAX_OTHER_DROP
    cer_not_worse = cer_base is None or cer_new is None or cer_new <= cer_base + MAX_OTHER_DROP
    passed = (alarm_ok and cer_not_worse) or (cer_ok and alarm_not_worse)
    return {"alarm_relative": None if alarm_rel is None else round(alarm_rel, 4),
            "alarm_absolute_change": None if alarm_base is None or alarm_new is None else round(alarm_new - alarm_base, 4),
            "cer_relative": None if cer_rel is None else round(cer_rel, 4),
            "passed": passed}


def failure_cases(rows: list[dict[str, Any]], outputs: dict[str, MethodOutput]) -> list[dict[str, Any]]:
    """逐張列出錯在哪裡（報告的「失敗案例」，docs/02 第 3 節第 7 點：至少三類失敗案例）。"""
    cases = []
    for row in rows:
        output = outputs[row["image_id"]]
        truth, data = row["ground_truth"], output.data
        problems = []
        truth_readable = row["quality_status"] == "readable"
        if truth_readable and data["quality_status"] != "readable":
            problems.append(f"可讀照片被判成 {data['quality_status']}（{','.join(data['quality_issues']) or '無細項'}）")
        if not truth_readable and data["quality_status"] == "readable":
            problems.append(f"應判 {row['quality_status']}，卻當成可讀")
        code, expected = alarm_of(data["alarm_code"]), alarm_of(truth.get("alarm_code"))
        if code is not None and code != expected:
            problems.append(f"警報碼讀錯：{code}（答案 {expected}）" + ("，而且沒有標示" if output.status == "success" else ""))
        if truth_readable and expected and code is None and data["quality_status"] == "readable":
            problems.append(f"警報碼沒輸出（答案 {expected}）")
        if truth_readable:
            outcomes = reading_outcomes(truth["readings"], data["readings"])
            wrong = [f"{t['name']} {t['value']}{t['unit']}" for t, o in zip(truth["readings"], outcomes) if o == "wrong"]
            if wrong:
                problems.append("讀值讀錯：" + "、".join(wrong))
        if problems:
            cases.append({"image_id": row["image_id"], "kind": row["kind"], "truth_status": row["quality_status"],
                          "output_status": data["quality_status"], "envelope_status": output.status,
                          "problems": problems, "warnings": output.warnings})
    return cases


# ===========================================================================
# 五、報告
# ===========================================================================

def _fmt_rate(item: dict[str, Any]) -> str:
    rate = item.get("rate")
    if rate is None:
        return "—"
    extra = f"（{item['successes']}/{item['total']}）" if "successes" in item else f"（{item['errors']}/{item['chars']} 字）"
    return f"{rate * 100:.1f}%{extra}"


def _target_mark(name: str, value: float | None) -> str:
    if value is None:
        return "—"
    target = TARGETS[name]
    lower_is_better = name in ("cer_whole", "high_confidence_error_rate", "latency_p95_ms")
    return "✅" if (value <= target if lower_is_better else value >= target) else "❌"


def markdown_report(report: dict[str, Any]) -> str:
    """把評估結果整理成給人看的 Markdown（中文）。每個方法一欄；「達標」看的是改良版（完整流程）。"""
    split, results = report["split"], report["methods"]
    names = list(results)
    labels = [METHOD_LABELS.get(name, name) for name in names]
    metrics = {name: results[name]["metrics"] for name in names}
    main = metrics.get("improved")
    lines = [f"# M2 評估報告｜{split}", "",
             f"- 時間：{report['run']['finished_at']}　平台：{report['run']['platform']}　Tesseract：{report['run']['engine']}"
             # 舊報告（10/17 以前）沒有 ocr_engine，那時改良版一律是 Tesseract
             f"　改良版讀字引擎：{report['run'].get('ocr_engine', DEFAULT_ENGINE)}（baseline 一律是 Tesseract）",
             f"- 照片：{report['images']} 張（每個方法跑同一批照片）",
             f"- 信心門檻：警報碼 {report['run']['thresholds']['alarm_code']}、讀值 {report['run']['thresholds']['reading']}"
             f"（{report['run']['thresholds']['version']}，由驗證組選出）",
             "- 這是「本 PoC 測試結果」，不代表真實工廠的準確率（docs/02 第 9 節）。",
             "- 契約門檻只看 holdout 的正式結果；development、validation 的數字只供開發參考。",
             "- 人工框選螢幕的成績另外列：「改良版（人工框選螢幕）」用標註的螢幕四個角代替自動找螢幕，模擬使用者手動框選"
             "（第 6 步）；用到了答案當輸入，不是模型原始成績，「改良版達標」只看自動找螢幕的改良版。",
             *([note] if (note := manual_fallback_note(report)) else []), "",
             "## 契約第 9 節指標", "",
             "| 指標 | 契約門檻 | " + " | ".join(labels) + " | 改良版達標 |",
             "|---|---|" + "---|" * len(names) + "---|"]
    rows = [("警報碼正確率", "≥ 90%", "alarm_accuracy"), ("CER（完整文字，主要）", "≤ 12%", "cer_whole"),
            ("數值＋單位正確率", "≥ 85%", "reading_accuracy"), ("不可讀照片召回率", "≥ 90%", "unreadable_recall"),
            ("不可讀照片精確率", "≥ 80%", "unreadable_precision"), ("高信心錯誤率", "≤ 5%", "high_confidence_error_rate")]
    for label, target, key in rows:
        cells = " | ".join(_fmt_rate(metrics[name][key]) for name in names)
        mark = _target_mark(key, main[key].get("rate")) if main else "—"
        lines.append(f"| {label} | {target} | {cells} | {mark} |")
    lines.append("| CER（Tesseract 原文，對照） | — | "
                 + " | ".join(_fmt_rate(metrics[n]["cer_tesseract"]) for n in names) + " | — |")
    not_applicable = [f"{METHOD_LABELS.get(n, n)}：{metrics[n]['cer_tesseract']['not_applicable']}"
                      for n in names if metrics[n]["cer_tesseract"].get("not_applicable")]
    lines.append("| CER（逐行，對照） | — | " + " | ".join(_fmt_rate(metrics[n]["cer_line"]) for n in names) + " | — |")
    lines.append("| 有輸出的比例（警報碼） | — | "
                 + " | ".join(_fmt_rate(metrics[n]["output_rate"]["alarm_code"]) for n in names) + " | — |")
    lines.append("| 有輸出的比例（讀值） | — | "
                 + " | ".join(_fmt_rate(metrics[n]["output_rate"]["readings"]) for n in names) + " | — |")
    lines.append("| 可讀照片被誤拒的比例 | — | "
                 + " | ".join(_fmt_rate(metrics[n]["readable_false_reject_rate"]) for n in names) + " | — |")
    p95 = [metrics[n]["latency_ms"]["p95"] for n in names]
    mark = _target_mark("latency_p95_ms", main["latency_ms"]["p95"]) if main else "—"
    lines.append("| 單張處理時間 p95（毫秒） | ≤ 5000（Mac） | " + " | ".join(str(v) for v in p95)
                 + f" | {mark}（非 Mac 僅供參考） |")
    lines += ["", "- 正確率的分母是「應該有的值」全部，沒輸出也算沒答對；「有輸出的比例」看拒答了多少。",
              *([f"- CER（Tesseract 原文）不適用：{'；'.join(not_applicable)}。"] if not_applicable else []),
              "- 這份只有**模型原始結果**。人工覆核後的資料品質要從覆核紀錄另外算（docs/02 第 9 節），目前資料集沒有覆核紀錄。"]
    if "relative_improvement" in report:
        rel = report["relative_improvement"]
        lines += ["", "## 改良版相對 baseline 的改善", "",
                  f"- 警報碼正確率：相對 {rel['alarm_relative']}、絕對 {rel['alarm_absolute_change']}",
                  f"- CER（完整文字）：相對 {rel['cer_relative']}",
                  f"- 規則（任一項相對改善 ≥ 10%，另一項不變差超過 2 個百分點）：{'✅ 通過' if rel['passed'] else '❌ 未通過'}"]
    lines += ["", "## 輸出了但錯的數量（安靜讀錯，最危險）", "",
              "| | " + " | ".join(labels) + " |", "|---|" + "---|" * len(names),
              "| 警報碼輸出但錯 | " + " | ".join(str(metrics[n]["alarm_wrong_outputs"]) for n in names) + " |",
              "| 讀值輸出但錯 | " + " | ".join(str(metrics[n]["reading_outcomes"]["wrong"]) for n in names) + " |",
              "| 讀值沒輸出 | " + " | ".join(str(metrics[n]["reading_outcomes"]["missed"]) for n in names) + " |",
              "", "## 品質判斷（答案 → 輸出）", "", "| 組合 | " + " | ".join(labels) + " |", "|---|" + "---|" * len(names)]
    for key in sorted(set().union(*(metrics[n]["quality_matrix"] for n in names))):
        lines.append(f"| {key} | " + " | ".join(str(metrics[n]["quality_matrix"].get(key, 0)) for n in names) + " |")
    lines += ["", "## 暖機（第一張，不算進 p95）", ""]
    lines += [f"- {METHOD_LABELS.get(n, n)}：{results[n]['warmup']}" for n in names]
    lines += ["", "## 版本", ""]
    lines += [f"- {METHOD_LABELS.get(n, n)}：`{results[n]['model_version']}`" for n in names]
    if "improved" in results:
        lines += ["", "## 改良版的失敗案例", ""]
        cases = results["improved"]["failures"]
        if not cases:
            lines.append("（沒有）")
        for case in cases:
            lines.append(f"- **{case['image_id']}**（{case['kind']}，答案 {case['truth_status']} → 輸出 "
                         f"{case['output_status']}，信封 {case['envelope_status']}）：{'；'.join(case['problems'])}")
    return "\n".join(lines) + "\n"


def evaluate(split: str, *, engine: str = DEFAULT_ENGINE, final_holdout: bool = False, labels_file: Path = LABELS_FILE,
             load: Callable[[dict[str, Any]], np.ndarray] | None = None,
             methods: dict[str, MethodRunner] | None = None) -> dict[str, Any]:
    """
    跑一個 split 的完整評估，回傳報告（dict）。engine 是改良版的讀字引擎（見 ENGINES；不看 RTU_OCR_ENGINE）。
    load、methods 可以換成假的（測試用）。
    """
    if engine not in ENGINES:
        raise ValueError(f"讀字引擎只能是 {'、'.join(ENGINES)}")
    rows = load_split(split, labels_file=labels_file, final_holdout=final_holdout)
    load = load or image_pixels
    methods = methods or METHODS
    results = {}
    for name, runner in methods.items():
        with using_engine(engine):
            outputs, warmup = run_method(rows, runner, load)
        fallbacks = [image_id for image_id, o in outputs.items() if "+fallback" in (o.model_version or "")]
        if fallbacks:
            raise ValueError(f"{METHOD_LABELS.get(name, name)}有 {len(fallbacks)} 張因 Paddle 出錯改走 Tesseract"
                             f"（{'、'.join(fallbacks)}）：不能把 Tesseract 的結果記成 Paddle 的成績；"
                             "請在裝好 Paddle 的環境重跑，或改用 --engine tesseract")
        first = next(iter(outputs.values()), None)
        results[name] = {
            "model_version": first.model_version if first else None,
            "warmup": warmup,
            "metrics": compute_metrics(rows, outputs),
            "failures": failure_cases(rows, outputs),
            # 人工框選那一欄：框被擋下、改用自動找螢幕的照片（明確標示，不算人工框選成功）
            **({"manual_screen_fallbacks": manual_screen_fallbacks(rows, outputs)}
               if runner is run_improved_manual_screen else {}),
            "per_image": {image_id: {"status": o.status, "processing_ms": o.processing_ms, "warnings": o.warnings,
                                     "data": o.data} for image_id, o in outputs.items()},
        }
    try:
        tesseract = ocr_engine.tesseract_version()
    except ocr_engine.OcrEngineError:
        tesseract = None
    report = {"split": split, "images": len(rows), "methods": results,
              "run": {"finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "platform": sys.platform, "engine": tesseract, "ocr_engine": engine,
                      "thresholds": {key: value for key, value
                                     in improved.load_thresholds(thresholds_file(engine)).__dict__.items()
                                     if key != "source"}}}
    if "baseline" in results and "improved" in results:
        report["relative_improvement"] = relative_improvement(results["baseline"]["metrics"],
                                                              results["improved"]["metrics"])
    return report


def publishable(report: dict[str, Any]) -> dict[str, Any]:
    """
    要提交的版本：彙總數字、失敗案例、版本、暖機與執行條件，拿掉逐張的 OCR 輸出（per_image）。
    逐張輸出含照片裡讀到的文字，只留在本機的 runtime/（組長 10/9）。
    """
    methods = {name: {key: value for key, value in result.items() if key != "per_image"}
               for name, result in report["methods"].items()}
    return {**report, "methods": methods}


def to_json(data: Any) -> str:
    """
    報告寫成 JSON 文字。allow_nan=False 是護欄：資料裡如果還有 NaN、Infinity（不是合法 JSON），直接丟 ValueError，
    不會安靜寫出評估頁讀不了的檔案（組長 10/10）。default=str：日期之類的物件轉成文字。
    """
    return json.dumps(data, ensure_ascii=False, indent=2, default=str, allow_nan=False)


def publish(report: dict[str, Any], publish_dir: Path = PUBLISH_DIR) -> Path:
    """
    把開發組或驗證組的報告存到 reports/<split>/（report.md、metrics.json）。holdout 一律拒絕。
    已提交的 reports/<split>/ 是 Tesseract 的報告：改良版用 Paddle 跑的也拒絕（只留本機），不蓋掉它。
    """
    if report["split"] not in ("development", "validation"):
        raise ValueError("只有 development、validation 的報告可以提交；holdout 的結果只留在本機")
    if report.get("run", {}).get("ocr_engine", DEFAULT_ENGINE) != DEFAULT_ENGINE:
        raise ValueError(PUBLISH_TESSERACT_ONLY)
    out_dir = publish_dir / report["split"]
    out_dir.mkdir(parents=True, exist_ok=True)
    # newline="\n"：Windows 上 write_text 預設會把換行轉成 CRLF，指定 LF 才跟 Mac 產生的一樣（.gitattributes 也規定 LF）
    (out_dir / "report.md").write_text(markdown_report(report), encoding="utf-8", newline="\n")
    content = to_json(publishable(report))
    (out_dir / "metrics.json").write_text(content + "\n", encoding="utf-8", newline="\n")
    return out_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M2 評估：baseline 與改良版跑同一批照片，算契約第 9 節的指標")
    parser.add_argument("--split", required=True, choices=SPLITS)
    parser.add_argument("--engine", choices=ENGINES, default=DEFAULT_ENGINE,
                        help="改良版的讀字引擎（預設 tesseract，跟以前一樣；不看 RTU_OCR_ENGINE）")
    parser.add_argument("--final-holdout", action="store_true",
                        help="只有組長最後正式評分時才加；跑過 holdout 之後不能再調整任何規則或門檻")
    parser.add_argument("--out", type=Path, default=None, help="報告存放的資料夾（預設 runtime/m2_evaluation/）")
    parser.add_argument("--publish", action="store_true",
                        help="另外存一份要提交的報告到 app/modules/evidence_ocr/reports/<split>/（只限 development、validation）")
    args = parser.parse_args(argv)
    if args.publish and args.engine != DEFAULT_ENGINE:
        parser.error(PUBLISH_TESSERACT_ONLY)       # 一開始就擋，不白跑一整輪
    try:
        report = evaluate(args.split, engine=args.engine, final_holdout=args.final_holdout)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = args.out or OUTPUT_DIR / f"{args.split}_{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    markdown = markdown_report(report)
    (out_dir / "report.md").write_text(markdown, encoding="utf-8", newline="\n")
    (out_dir / "report.json").write_text(to_json(report),
                                         encoding="utf-8", newline="\n")
    print(markdown)
    print(f"報告已存到：{out_dir}")
    if args.publish:
        try:
            print(f"要提交的報告已存到：{publish(report)}")
        except ValueError as error:
            print(error, file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
