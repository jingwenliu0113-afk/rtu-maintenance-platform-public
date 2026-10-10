"""
M2 改良版：品質檢查 → 找螢幕、轉正、增強 → OCR → 結構化解析 → 信心門檻（docs/02 第 7.2 節）。

在整體流程中的位置（跟 baseline.py 輸出同一種格式，router.py 的 OCR 端點改用這個）：

    router.py 收到「辨識這張圖」
        → screen.find_screen        找螢幕四個角（OpenCV：多層門檻＋Canny 找四邊形，挑裡面最像一排排字的）
        → quality.measure/precheck  空白、模糊、過曝、找不到螢幕（screen_not_found）→ 直接回 needs_recapture，不讀字
        → preprocess.rectify        透視校正、字高統一 40 像素、選灰階通道、必要時去雜訊、拉開對比
        → ocr_engine.run_tesseract  Tesseract 第 6 種版面模式（整塊是排好的文字）
        → dot_matrix                讀值、單位、警報碼那幾個字改用 5×7 點陣模板比對重新認（Tesseract 不認得這種字型）
        → screen.map_box_to_original  OCR 的框用反矩陣映回原圖座標
        → parsing.parse_words       跟 baseline 同一套正規表示式抽警報碼和讀值（不猜、不改字）
        → quality.final_check       讀不到設備關鍵字 → unrelated／needs_recapture；反光太大、字被切到 → needs_recapture
        → _apply_thresholds         信心不夠、警報列讀不懂 → 不輸出那個欄位、標示要人工確認

跟 baseline 的差別（docs/02 第 7.1、7.2 節）：
    baseline 整張原圖直接讀、讀到什麼就輸出；改良版先判斷照片能不能用，只讀螢幕那一塊，讀到的值信心不夠就不輸出。

信心門檻（docs/02 第 7.2 節第 4 點、第 9 節）：
    門檻存在 improved_thresholds.json，由 calibrate.py 用「驗證組」（validation）自動選出來；
    開發組用來設計方法和品質門檻，鎖定測試組（holdout）完全不用來調。選法見 calibrate.py。

「不能用正規表示式硬改」（docs/02 第 7.2 節第 3 點、第 10 節）：
    parsing.py 只接受完全符合格式的字（例如 "E07"）。OCR 讀成 "E@?"、"EO7" 時，這裡不會把它改成 "E07"，
    而是讓 alarm_code = null、狀態標成 needs_review，並在 warnings 說明「讀到 ALARM 但後面的代碼讀不懂，請人工對照原圖」。

點陣字型（第 5 步第二輪，2026-10-09）：
    面板的 5×7 點陣字型把 0 寫成中間有斜線的「Ø」，Tesseract 常把它讀成 8（12.0 → 12.8）、3 讀成 S，
    而且讀錯的信心跟讀對的差不多，信心門檻擋不乾淨。所以 Tesseract 只負責「找到 SAT、RAT、OAD、ALARM 後面是哪個字」，
    那幾個字改用 dot_matrix.py 的模板比對重新認，信心也改用比對的把握度（方法與限制見 dot_matrix.py）。
    raw_text、normalized_text、text_blocks 仍是 Tesseract 的原始結果（docs/02 第 4.2 節：原始文字不改）；
    每個重新認的字，Tesseract 讀成什麼、模板認成什麼，都記在 details["reread"]。
"""

import argparse
import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from app.modules.evidence_ocr import dot_matrix, ocr_engine, preprocess, quality, screen
from app.modules.evidence_ocr.image_files import ImageCheckError, check_image
from app.modules.evidence_ocr.ocr_engine import OcrOutput, OcrWord
from app.modules.evidence_ocr.parsing import PARSER_VERSION, READING_NAMES, ParsedText, parse_words

# 方法名稱：寫進 model_version，跟 baseline（baseline-raw）分開
IMPROVED_NAME = "improved"
# 信心門檻檔（calibrate.py 產生；跟程式放在一起，版本跟著 git 走）
THRESHOLDS_FILE = Path(__file__).with_name("improved_thresholds.json")
# 設備畫面一定會有的關鍵字（parsing.py 抽欄位時用的名稱）。一個都讀不到，就不是能讀的設備畫面
ANCHOR_WORDS = frozenset({"ALARM", *READING_NAMES})
# 「ALARM NONE」：畫面明確寫著沒有警報
ALARM_NONE_PATTERN = re.compile(r"\bALARM\s+NONE\b")
# 畫面上有「ALARM」這個字（用來判斷「有警報列，但代碼讀不懂」）
ALARM_WORD_PATTERN = re.compile(r"\bALARM\b")

# 給覆核的人的固定提醒
NEEDS_RECAPTURE_WARNING = "照片品質不足，未輸出警報碼與讀值，請依建議重拍（docs/02 第 5.3 節）。"
UNRELATED_WARNING = "這張照片不像設備畫面，未輸出任何辨識結果，也不會送給後續模組（docs/02 第 10 節）。"

OcrFunction = Callable[[np.ndarray], OcrOutput]


@dataclass
class Thresholds:
    """
    信心門檻（0～1）：欄位的信心低於門檻就不輸出。
    alarm_code 給警報碼、reading 給每一個讀值；version 會寫進 model_version；source 是怎麼選出來的（追溯用）。
    """
    alarm_code: float
    reading: float
    version: str = "thr-unset"
    source: dict[str, Any] = field(default_factory=dict)


# 門檻檔不存在時用的保守預設：幾乎不輸出（寧可多請人工確認，也不要輸出沒驗證過的值）
SAFE_DEFAULT_THRESHOLDS = Thresholds(alarm_code=0.99, reading=0.99, version="thr-default")
# calibrate.py 量「門檻之前」的原始結果時用：全部輸出
NO_THRESHOLDS = Thresholds(alarm_code=0.0, reading=0.0, version="thr-none")


def load_thresholds(path: Path = THRESHOLDS_FILE) -> Thresholds:
    """讀門檻檔；檔案不存在就用保守預設（SAFE_DEFAULT_THRESHOLDS）。"""
    if not path.exists():
        return SAFE_DEFAULT_THRESHOLDS
    content = json.loads(path.read_text(encoding="utf-8"))
    return Thresholds(alarm_code=float(content["alarm_code"]), reading=float(content["reading"]),
                      version=str(content["version"]), source=content)


@dataclass
class ImprovedResult:
    """
    一次改良版辨識的結果，router 會把它包進 SuccessEnvelope。

    data           契約第 4.2 節的欄位（跟 baseline 同一組 key）
    status         信封的 status："success"（全部欄位都有把握）或 "needs_review"（要重拍、非設備畫面、有欄位沒輸出）
    confidence     整體信心（已輸出欄位信心的平均）；什麼都沒輸出時是 None
    details        追溯用的細節（品質數字、前處理參數、哪些欄位因為什麼沒輸出），存進紀錄但不放進 API 回應
    candidates     套門檻「之前」的警報碼和讀值（含信心），calibrate.py 選門檻用
    """
    data: dict[str, Any]
    status: str
    confidence: float | None
    model_version: str
    processing_ms: int
    warnings: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)
    candidates: dict[str, Any] = field(default_factory=dict)


def build_model_version(engine_version: str, thresholds: Thresholds) -> str:
    """model_version 包含方法、每一段的版本、OCR 引擎、解析規則與門檻版本（docs/02 第 4.2 節、第 7.2 節第 6 點）。"""
    return "+".join([IMPROVED_NAME, screen.SCREEN_VERSION, quality.QUALITY_VERSION, preprocess.PREPROCESS_VERSION,
                     engine_version, f"psm{ocr_engine.IMPROVED_PAGE_SEGMENTATION_MODE}",
                     dot_matrix.DOT_MATRIX_VERSION, PARSER_VERSION, thresholds.version])


def _default_ocr(image: np.ndarray) -> OcrOutput:
    """改良版用的 OCR：本機 Tesseract、版面模式 6。"""
    return ocr_engine.run_tesseract(image, page_segmentation_mode=ocr_engine.IMPROVED_PAGE_SEGMENTATION_MODE)


def _engine_version(ocr: OcrFunction | None) -> str:
    """OCR 引擎版本；被擋下來沒有跑 OCR 時也要寫進 model_version，所以另外查。查不到（沒裝、測試用假的）就寫 unknown。"""
    if ocr is not None:
        return "ocr-injected"
    try:
        return ocr_engine.tesseract_version()
    except ocr_engine.OcrEngineError:
        return "tesseract-unknown"


def _empty_data(evidence_id: str, sha256: str, report: quality.QualityReport,
                screen_region: list[list[int]] | None) -> dict[str, Any]:
    """被品質檢查擋下時的欄位（docs/02 第 5.3 節：alarm_code=null、readings=[]）。"""
    return {
        "evidence_id": evidence_id,
        "sha256": sha256,
        "quality_status": report.status,
        "quality_issues": report.issues,
        "screen_region": screen_region,
        "raw_text": "",
        "normalized_text": "",
        "alarm_code": None,
        "alarm_box": None,
        "readings": [],
        "text_blocks": [],
        "field_confidence": {},
        "review_status": "unreviewed",
    }


def _map_words(words: list[OcrWord], inverse: np.ndarray, width: int, height: int) -> list[OcrWord]:
    """把 OCR 的每個字的框，從「轉正後的圖」映回原圖座標（先扣掉補邊，再用反矩陣轉換）。"""
    return [OcrWord(text=word.text, confidence=word.confidence, line_id=word.line_id,
                    bbox=screen.map_box_to_original(preprocess.unpad_box(word.bbox), inverse, width, height))
            for word in words]


def _crop(image: np.ndarray, box: list[int], pad: int = 3) -> np.ndarray:
    """從轉正後的圖裁出一個字的範圍（四周多留 pad 像素，避免切到筆畫邊緣）。"""
    height, width = image.shape[:2]
    x0, y0, x1, y1 = box
    return image[max(0, y0 - pad):min(height, y1 + pad), max(0, x0 - pad):min(width, x1 + pad)]


def reread_fields(image: np.ndarray, words: list[OcrWord]) -> tuple[list[OcrWord], list[dict[str, Any]]]:
    """
    把「SAT／RAT／OAD 後面的數值和單位」、「ALARM 後面的代碼」改用點陣模板比對重新認。
    名稱本身被 Tesseract 讀錯（例如 0AD）時，先用模板認回名稱（修正 1）。

    只處理同一行、緊接在關鍵字後面的字（Tesseract 負責排版和找位置，模板比對負責認字）。
    模板認不出來（切字失敗、不符合格式）時，文字保留 Tesseract 的，但信心設成 0：
    Tesseract 對這種字型的信心不可信，寧可交給信心門檻擋下、請人工確認。
    回傳 (換過的字清單, 每個重新認的字的紀錄)。words 本身不會被改。
    """
    result = list(words)
    log: list[dict[str, Any]] = []

    def replace(index: int, field_name: str, reader, pitch: float | None) -> None:
        word = result[index]
        reading = reader(_crop(image, word.bbox), pitch)
        text = reading.text if reading.text is not None else word.text
        confidence = reading.confidence if reading.text is not None else 0.0
        result[index] = OcrWord(text=text, confidence=round(confidence, 4), bbox=word.bbox, line_id=word.line_id)
        log.append({"field": field_name, "tesseract": word.text, "tesseract_confidence": word.confidence,
                    "dot_matrix": reading.text, "confidence": round(confidence, 4)})

    # 修正 1：名稱也用模板比對。Tesseract 讀出的短字（2～4 個字元）不是關鍵字、後面同一行還有字時，
    # 裁出來看是不是 SAT／RAT／OAD（例如 OAD 被讀成 0AD）；是的話換成那個名稱，下面就會接著重認它的數值和單位
    for index, word in enumerate(words):
        has_next = index + 1 < len(words) and words[index + 1].line_id == word.line_id
        if has_next and 2 <= len(word.text) <= 4 and word.text.upper() not in ANCHOR_WORDS:
            reading = dot_matrix.read_name(_crop(image, word.bbox))
            if reading.text is not None:
                result[index] = OcrWord(text=reading.text, confidence=round(reading.confidence, 4), bbox=word.bbox,
                                        line_id=word.line_id)
                log.append({"field": "name", "tesseract": word.text, "tesseract_confidence": word.confidence,
                            "dot_matrix": reading.text, "confidence": round(reading.confidence, 4)})
    words = list(result)

    for index, word in enumerate(words):
        name = word.text.upper()
        # 緊接在後、同一行、而且本身不是另一個關鍵字的字（例如單位被漏讀時，後面的 OAD 不能被當成單位重認）
        following = [k for k in (index + 1, index + 2) if k < len(words) and words[k].line_id == word.line_id
                     and words[k].text.upper() not in ANCHOR_WORDS]
        if (name == "ALARM" or name in READING_NAMES) and following:
            # 修正 2：用這個名稱（字數已知）量這一行的字距，切字時才不會把被拉寬的單一個字誤當成兩個字
            pitch = dot_matrix.line_pitch(_crop(image, word.bbox, pad=0), len(name))
        if name == "ALARM" and following:
            replace(following[0], "alarm_code", dot_matrix.read_alarm, pitch)
        elif name in READING_NAMES and following:
            replace(following[0], f"{name}.value", dot_matrix.read_value, pitch)
            # 單位那個字：3 個字元以內都重認（修正 3：Tesseract 會把 C 讀成「(fe」這種 3 個字元），由模板判斷是不是 C 或 %
            if len(following) > 1 and following[1] == following[0] + 1 and len(words[following[1]].text) <= 3:
                replace(following[1], f"{name}.unit", dot_matrix.read_unit, pitch)
    return result, log


def count_anchor_words(normalized_text: str) -> int:
    """讀到幾個「不同的」設備關鍵字（ALARM、SAT、RAT、OAD）。要整個字一樣才算，「SATURDAY」不算 SAT。"""
    tokens = set(normalized_text.split())
    return len(ANCHOR_WORDS & tokens)


def _apply_thresholds(parsed: ParsedText, thresholds: Thresholds) -> tuple[list[str], list[dict[str, Any]]]:
    """
    套用信心門檻與解析衝突檢查，直接修改 parsed（把不輸出的欄位拿掉）。
    回傳 (給使用者的提醒, 沒輸出的欄位清單)。

    警報碼不輸出的情況：
      1. 信心低於門檻（docs/02 第 7.2 節第 4 點）
      2. 畫面有「ALARM」但後面不是格式正確的代碼、也不是 NONE（例如 "ALARM E@?"）→ 讀不懂，不能猜
      3. 根本沒讀到「ALARM」那一行 → 不知道有沒有警報，不能當成「沒有警報」
      4. 讀到兩個以上不同的警報碼 → 解析衝突（docs/02 第 7.2 節第 4 點）
    讀值不輸出的情況：信心低於門檻；或畫面有讀值名稱（例如 SAT）但數值、單位讀不懂。
    """
    text = parsed.normalized_text
    warnings: list[str] = []
    withheld: list[dict[str, Any]] = []

    # ---- 警報碼 ----
    codes = set(re.findall(r"\bALARM\s+(E\d{2})\b", text))
    if parsed.alarm_code is not None:
        if len(codes) > 1:
            withheld.append({"field": "alarm_code", "reason": "conflict", "candidates": sorted(codes)})
            warnings.append(f"畫面上讀到不只一個警報碼（{'、'.join(sorted(codes))}），未輸出，請人工對照原圖確認。")
        elif parsed.alarm_confidence < thresholds.alarm_code:
            withheld.append({"field": "alarm_code", "reason": "low_confidence",
                             "confidence": parsed.alarm_confidence, "threshold": thresholds.alarm_code})
            warnings.append(f"警報碼的辨識信心 {parsed.alarm_confidence:.2f} 低於門檻 {thresholds.alarm_code:.2f}，"
                            "未輸出，請人工對照原圖輸入。")
        if withheld:
            parsed.alarm_code, parsed.alarm_confidence, parsed.alarm_box = None, None, None
    elif ALARM_WORD_PATTERN.search(text) and not ALARM_NONE_PATTERN.search(text):
        withheld.append({"field": "alarm_code", "reason": "unparseable"})
        warnings.append("讀到「ALARM」但後面的代碼讀不懂，未輸出警報碼（不以規則猜測），請人工對照原圖輸入。")
    elif not ALARM_WORD_PATTERN.search(text):
        withheld.append({"field": "alarm_code", "reason": "alarm_line_not_found"})
        warnings.append("沒有讀到警報列（ALARM），無法判斷有沒有警報，請人工對照原圖確認。")

    # ---- 讀值 ----
    kept = []
    for reading in parsed.readings:
        if reading.confidence < thresholds.reading:
            withheld.append({"field": reading.name, "reason": "low_confidence",
                             "confidence": reading.confidence, "threshold": thresholds.reading})
            warnings.append(f"{reading.name} 的辨識信心 {reading.confidence:.2f} 低於門檻 {thresholds.reading:.2f}，"
                            "未輸出，請人工對照原圖輸入。")
        else:
            kept.append(reading)
    parsed.readings = kept
    output_names = {reading.name for reading in parsed.readings}
    seen_names = set(text.split()) & set(READING_NAMES)
    for name in sorted(seen_names - output_names - {item["field"] for item in withheld}):
        withheld.append({"field": name, "reason": "unparseable"})
        warnings.append(f"讀到 {name} 但數值或單位讀不懂，未輸出，請人工對照原圖輸入。")
    return warnings, withheld


def run_improved(pixels: np.ndarray, *, evidence_id: str, sha256: str, ocr: OcrFunction | None = None,
                 thresholds: Thresholds | None = None) -> ImprovedResult:
    """
    對一張圖跑改良版，回傳契約第 4.2 節的欄位。流程見檔案開頭。

    參數：
        pixels       解碼後的圖片（OpenCV BGR 陣列，已依 EXIF 轉正）
        evidence_id  這張圖的證據編號，原樣放進結果
        sha256       原檔的雜湊，原樣放進結果
        ocr          讀字用的函式；不給就用本機 Tesseract（版面模式 6）。測試時可以換成假的。
        thresholds   信心門檻；不給就讀 improved_thresholds.json。calibrate.py 傳 NO_THRESHOLDS 量原始結果。

    OCR 引擎不能用或逾時，會丟 ocr_engine.OcrEngineError，由 router 轉成「可以重試」的錯誤。
    """
    thresholds = thresholds or load_thresholds()
    read_text = ocr or _default_ocr
    started = time.perf_counter()
    height, width = pixels.shape[:2]

    # ---- 1. 找螢幕、量品質；明顯不能用的直接擋下（不讀字）----
    found = screen.find_screen(pixels)
    metrics = quality.measure(pixels, found)
    screen_region = screen.clip_quad(found.quad, width, height) if found.quad is not None else None
    report = quality.precheck(metrics)
    if report is not None:
        return _rejected(evidence_id, sha256, report, screen_region, None, thresholds, ocr, started)

    # ---- 2. 轉正、增強、OCR；框映回原圖 ----
    rectified = preprocess.rectify(pixels, found.quad, found.char_height)
    output = read_text(rectified.image)
    # 原始文字（raw_text、normalized_text、text_blocks）用 Tesseract 讀到的；欄位（警報碼、讀值）用重新認過的
    parsed_text = parse_words(_map_words(output.words, rectified.inverse, width, height))
    reread_words, reread_log = reread_fields(rectified.image, output.words)
    parsed = parse_words(_map_words(reread_words, rectified.inverse, width, height))

    # ---- 3. 讀完字再判一次品質（是不是設備畫面、反光、裁切、字太小）----
    report = quality.final_check(metrics, count_anchor_words(parsed_text.normalized_text))
    if report.status != "readable":
        return _rejected(evidence_id, sha256, report, screen_region, (output, parsed_text, rectified), thresholds,
                         ocr, started)

    # ---- 4. 信心門檻、解析衝突 ----
    candidates = {"alarm_code": parsed.alarm_code, "alarm_confidence": parsed.alarm_confidence,
                  "readings": [reading.as_dict() for reading in parsed.readings]}
    threshold_warnings, withheld = _apply_thresholds(parsed, thresholds)

    field_confidence: dict[str, float] = {}
    if parsed.alarm_code is not None:
        field_confidence["alarm_code"] = parsed.alarm_confidence
    for reading in parsed.readings:
        field_confidence[reading.name] = reading.confidence

    data = {
        "evidence_id": evidence_id,
        "sha256": sha256,
        "quality_status": "readable",
        "quality_issues": report.issues,
        "screen_region": screen_region,
        "raw_text": output.raw_text,
        "normalized_text": parsed_text.normalized_text,
        "alarm_code": parsed.alarm_code,
        "alarm_box": parsed.alarm_box,
        "readings": [reading.as_dict() for reading in parsed.readings],
        "text_blocks": [block.as_dict() for block in parsed_text.text_blocks],
        "field_confidence": field_confidence,
        "review_status": "unreviewed",
    }
    return ImprovedResult(
        data=data,
        status="needs_review" if withheld else "success",
        confidence=_overall_confidence(field_confidence),
        model_version=build_model_version(output.engine_version, thresholds),
        processing_ms=round((time.perf_counter() - started) * 1000),
        warnings=report.advice + threshold_warnings,
        details={"quality_metrics": report.metrics.as_dict(), "preprocess": rectified.params,
                 "screen_candidates": found.candidates, "withheld": withheld, "reread": reread_log,
                 "thresholds": {"alarm_code": thresholds.alarm_code, "reading": thresholds.reading}},
        candidates=candidates,
    )


def _rejected(evidence_id: str, sha256: str, report: quality.QualityReport, screen_region: list[list[int]] | None,
              ocr_parts: tuple[OcrOutput, ParsedText, preprocess.Rectified] | None, thresholds: Thresholds,
              ocr: OcrFunction | None, started: float) -> ImprovedResult:
    """
    品質不合格的結果（docs/02 第 5.3 節）：status=needs_review、alarm_code=null、readings=[]、warnings 給重拍建議。

    needs_recapture 而且已經讀過字時，保留 raw_text 和 text_blocks（讓覆核的人知道讀到了什麼），但不輸出警報碼和讀值；
    unrelated 一律不保留任何文字（docs/02 第 10 節：非設備畫面可能有敏感內容，不保存可辨識的內容）。
    """
    data = _empty_data(evidence_id, sha256, report, screen_region)
    details: dict[str, Any] = {"quality_metrics": report.metrics.as_dict(), "withheld": []}
    engine_version = _engine_version(ocr)
    if ocr_parts is not None:
        output, parsed, rectified = ocr_parts
        engine_version = output.engine_version
        details["preprocess"] = rectified.params
        if report.status == "needs_recapture":
            data["raw_text"] = output.raw_text
            data["normalized_text"] = parsed.normalized_text
            data["text_blocks"] = [block.as_dict() for block in parsed.text_blocks]
    lead = UNRELATED_WARNING if report.status == "unrelated" else NEEDS_RECAPTURE_WARNING
    return ImprovedResult(
        data=data,
        status="needs_review",
        confidence=None,
        model_version=build_model_version(engine_version, thresholds),
        processing_ms=round((time.perf_counter() - started) * 1000),
        warnings=[lead, *report.advice],
        details=details,
        candidates={"alarm_code": None, "alarm_confidence": None, "readings": []},
    )


def _overall_confidence(field_confidence: dict[str, float]) -> float | None:
    """整體信心＝已輸出欄位信心的平均（跟 baseline 同一個算法）；一個欄位都沒輸出就是 None。"""
    if not field_confidence:
        return None
    return round(sum(field_confidence.values()) / len(field_confidence), 4)


def main() -> int:
    """命令列：對一張圖跑改良版，把結果印成 JSON（含追溯細節）。不存檔、不需要開網站。"""
    parser = argparse.ArgumentParser(description="M2 改良版：品質檢查＋找螢幕＋轉正增強＋OCR＋信心門檻")
    parser.add_argument("image", type=Path, help="圖片路徑（JPEG、PNG 或 WebP）")
    args = parser.parse_args()

    data = args.image.read_bytes()
    try:
        image = check_image(data)
        result = run_improved(image.pixels, evidence_id="(命令列測試)", sha256=hashlib.sha256(data).hexdigest())
    except (ImageCheckError, ocr_engine.OcrEngineError) as error:
        print(f"{error.code}：{error.message}", file=sys.stderr)
        return 1
    print(json.dumps({"status": result.status, "model_version": result.model_version,
                      "confidence": result.confidence, "processing_ms": result.processing_ms,
                      "warnings": result.warnings, **result.data, "details": result.details},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
