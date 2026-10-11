"""
M2 的 baseline（對照組）：整張原圖直接 OCR，再用固定的正規表示式抽警報碼和讀值（docs/02 第 7.1 節）。

在整體流程中的位置：

    router.py 收到「辨識這張圖」 → 【這個檔案】 → 回傳契約第 4.2 節的欄位
                                       │
                                       ├─ ocr_engine.run_tesseract：整張原圖交給 Tesseract
                                       └─ parsing.parse_words：抽出警報碼、讀值

baseline 刻意「什麼都不做」（docs/02 第 7.1 節）：
  - 不做品質檢查：模糊、反光的照片也照讀，不會回 needs_recapture
  - 不找螢幕、不轉正、不做前處理：窗簾、紙箱上的字也會一起讀進來
  - 不拒答：讀到什麼就輸出什麼
它的用途是當比較的起點；第 5 步的改良版要用同一批照片、同一種輸出格式跟它比（契約第 7.2 節第 5 點）。

也可以不開網站，直接對一張圖跑 baseline（看結果用，不會存檔）：

    python -m app.modules.evidence_ocr.baseline data_factory\\releases\\draft-v001\\m2\\images\\clean\\m2_clean_001.png
"""

import argparse
import hashlib
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from app.modules.evidence_ocr import ocr_engine
from app.modules.evidence_ocr.image_files import ImageCheckError, check_image
from app.modules.evidence_ocr.parsing import (PARSER_VERSION, TEXT_VERSION, ParsedText, clip_box, compose_text,
                                              normalize_text, parse_words)

# 方法名稱：會寫進 model_version，跟第 5 步的改良版分開
BASELINE_NAME = "baseline-raw"
# baseline 的結果一律提醒人工確認，因為它沒有品質檢查和拒答
BASELINE_WARNING = "baseline：未做品質檢查、螢幕定位與前處理，辨識結果請人工對照原圖確認。"


@dataclass
class BaselineResult:
    """一次 baseline 辨識的結果，router 會把它包進 SuccessEnvelope。"""
    data: dict[str, Any]                    # 契約第 4.2 節的欄位
    confidence: float | None                # 整體信心（0～1）；什麼都沒抽到時是 None
    model_version: str                      # 例如 "baseline-raw+tesseract-5.5.0+text-v1+regex-v2"
    processing_ms: int                      # 從開始 OCR 到解析完花了幾毫秒
    warnings: list[str] = field(default_factory=list)


def build_model_version(engine_version: str) -> str:
    """model_version 包含方法、OCR 引擎版本、文字組合版本、解析規則版本（docs/02 第 4.2 節）。"""
    return f"{BASELINE_NAME}+{engine_version}+{TEXT_VERSION}+{PARSER_VERSION}"


def text_source(engine_version: str) -> dict[str, Any]:
    """
    baseline 的全文怎麼來的（docs/02 第 4.2 節 text_source）：整張原圖交給引擎（預設版面模式），
    沒有前處理、沒有點陣重辨識。
    """
    return {"engine": engine_version, "engine_mode": f"psm{ocr_engine.OCR_PAGE_SEGMENTATION_MODE}",
            "preprocess": None, "reread": None, "composer": TEXT_VERSION}


def run_baseline(pixels: np.ndarray, *, evidence_id: str, sha256: str,
                 ocr: Callable[[np.ndarray], ocr_engine.OcrOutput] | None = None) -> BaselineResult:
    """
    對一張圖跑 baseline，回傳契約第 4.2 節的欄位。

    參數：
        pixels       解碼後的圖片（OpenCV BGR 陣列）
        evidence_id  這張圖的證據編號，原樣放進結果
        sha256       原檔的雜湊，原樣放進結果
        ocr          讀字用的函式；不給就用本機 Tesseract。測試時可以換成假的，不用真的裝 Tesseract。

    OCR 引擎不能用或逾時，會丟 ocr_engine.OcrEngineError，由 router 轉成「可以重試」的錯誤。
    """
    read_text = ocr or ocr_engine.run_tesseract
    started = time.perf_counter()
    output = read_text(pixels)
    parsed = parse_words(output.words)
    recognized_text = compose_text(output.words)
    height, width = pixels.shape[:2]
    _clip_all_boxes(parsed, width, height)
    processing_ms = round((time.perf_counter() - started) * 1000)

    # 每個欄位的信心：警報碼一個、每個讀值一個（docs/02 第 4.2 節 field_confidence）
    field_confidence: dict[str, float] = {}
    if parsed.alarm_code is not None:
        field_confidence["alarm_code"] = parsed.alarm_confidence
    for reading in parsed.readings:
        field_confidence[reading.name] = reading.confidence

    data = {
        "evidence_id": evidence_id,
        "sha256": sha256,
        # baseline 不做品質判斷，一律當成可讀（這正是它跟改良版要比較的地方）
        "quality_status": "readable",
        "quality_issues": [],
        # baseline 不找螢幕
        "screen_region": None,
        "screen_source": None,          # baseline 不找螢幕（人工框選也不適用；第 6 步）
        # 文字欄位（組長 10/10 第 E 點）：baseline 沒有重辨識，完整全文就是引擎讀到的字照行接起來
        "raw_text": output.raw_text,
        "recognized_text": recognized_text,
        "normalized_text": normalize_text(recognized_text),
        "tesseract_text": output.raw_text,                     # baseline 的引擎就是 Tesseract
        "text_source": text_source(output.engine_version),
        "text_rereads": [],
        "alarm_code": parsed.alarm_code,
        "alarm_box": parsed.alarm_box,                          # 沒有警報碼時是 None
        "readings": [reading.as_dict() for reading in parsed.readings],
        "text_blocks": [block.as_dict() for block in parsed.text_blocks],   # 沒有讀到字時是 []
        "field_confidence": field_confidence,
        "review_status": "unreviewed",
    }
    return BaselineResult(
        data=data,
        confidence=_overall_confidence(field_confidence),
        model_version=build_model_version(output.engine_version),
        processing_ms=processing_ms,
        warnings=[BASELINE_WARNING],
    )


def _clip_all_boxes(parsed: ParsedText, width: int, height: int) -> None:
    """把警報碼、讀值、文字區塊的框都限制在圖片裡面（組長規則：框不能超出圖片）。直接改 parsed。"""
    if parsed.alarm_box is not None:
        parsed.alarm_box = clip_box(parsed.alarm_box, width, height)
    for reading in parsed.readings:
        reading.bbox = clip_box(reading.bbox, width, height)
    for block in parsed.text_blocks:
        block.bbox = clip_box(block.bbox, width, height)


def _overall_confidence(field_confidence: dict[str, float]) -> float | None:
    """整體信心＝各欄位信心的平均；一個欄位都沒抽到就是 None（沒有東西可以有信心）。"""
    if not field_confidence:
        return None
    return round(sum(field_confidence.values()) / len(field_confidence), 4)


def main() -> int:
    """命令列：對一張圖跑 baseline，把結果印成 JSON。不存檔、不需要開網站。"""
    parser = argparse.ArgumentParser(description="M2 baseline：整張原圖直接 OCR（不做前處理）")
    parser.add_argument("image", type=Path, help="圖片路徑（JPEG、PNG 或 WebP）")
    args = parser.parse_args()

    data = args.image.read_bytes()
    try:
        image = check_image(data)
        result = run_baseline(image.pixels, evidence_id="(命令列測試)", sha256=hashlib.sha256(data).hexdigest())
    except (ImageCheckError, ocr_engine.OcrEngineError) as error:
        print(f"{error.code}：{error.message}", file=sys.stderr)
        return 1
    print(json.dumps({"model_version": result.model_version, "confidence": result.confidence,
                      "processing_ms": result.processing_ms, **result.data}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
