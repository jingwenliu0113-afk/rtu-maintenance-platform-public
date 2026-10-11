"""
M2 呼叫本機 OCR 引擎（Tesseract）讀字（docs/02 第 7.1、7.2 節）。

在整體流程中的位置：

    baseline.py 拿到圖片 → 【這個檔案：交給 Tesseract，拿回每個字、信心、位置】 → parsing.py 抽出警報碼和讀值

為什麼要包一層，不在各處直接呼叫 pytesseract：
  1. 換引擎只要改這裡：之後第 5 步如果要比較 EasyOCR，只要再寫一個回傳同樣格式（OcrOutput）的函式。
  2. 錯誤統一：找不到引擎、逾時，都轉成同一種 OcrEngineError，router 再回「可以重試」的錯誤
     （docs/02 第 10 節：OCR 引擎未載入或逾時，要回可重試的錯誤，不能弄丟原圖和 evidence_id）。
  3. 測試方便：測試可以把 run_tesseract 換成假的，不用每台電腦都裝 Tesseract。

Tesseract 是另外安裝的系統程式（pip 不會裝），安裝方式見 README「M2 本機 OCR」。
"""

from dataclasses import dataclass, field

import cv2
import numpy as np
import pytesseract

# 一張圖最多等幾秒；超過就放棄並回可重試的錯誤（契約 Mac 單張 p95 要 ≤ 5 秒，這裡留寬一點給第一次載入）
OCR_TIMEOUT_SECONDS = 30
# 英文語言檔：面板上只有英文字母、數字和 % 這類符號
OCR_LANGUAGE = "eng"
# 版面分析模式 3：全自動（Tesseract 的預設）。baseline 刻意不調整任何設定，所以用預設值
OCR_PAGE_SEGMENTATION_MODE = 3
# 改良版用的版面分析模式 6：「整塊是一個文字區塊、一行一行排好」。改良版已經把螢幕裁出來、轉正了，
# 不需要 Tesseract 再自己找哪裡有字；開發組比較 3、6、11（零散文字）三種，6 找到的行最多（見 improved.py）
IMPROVED_PAGE_SEGMENTATION_MODE = 6


@dataclass
class OcrWord:
    """Tesseract 讀出的一個「字」（以空白分隔的一串字元，例如 "ALARM"、"E07"、"12.4"）。"""
    text: str
    confidence: float               # 0～1；Tesseract 原本是 0～100，這裡換算成契約用的 0～1
    bbox: list[int]                 # 在原圖上的位置 [x0, y0, x1, y1]（左上角、右下角）
    line_id: tuple[int, int, int]   # 屬於哪一行：(區塊編號, 段落編號, 行編號)，同一行的字這三個數字一樣


@dataclass
class OcrOutput:
    """一張圖的辨識結果。"""
    words: list[OcrWord] = field(default_factory=list)
    raw_text: str = ""              # 原始文字：同一行的字用空白接起來，不同行換行
    engine_version: str = ""        # 例如 "tesseract-5.5.0"，會寫進 model_version 方便追溯


class OcrEngineError(Exception):
    """OCR 引擎不能用或逾時。code 對應 API 錯誤代碼；這類錯誤都可以稍後重試。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def tesseract_version() -> str:
    """回傳本機 Tesseract 的版本字串，例如 "tesseract-5.5.0"；找不到引擎就丟 OcrEngineError。"""
    try:
        return f"tesseract-{pytesseract.get_tesseract_version()}"
    except pytesseract.TesseractNotFoundError as error:
        raise OcrEngineError("OCR_ENGINE_UNAVAILABLE",
                             "找不到本機 OCR 引擎 Tesseract，請照 README 安裝 5.x 並加入 PATH，再重試。") from error


def run_tesseract(pixels: np.ndarray, *, page_segmentation_mode: int = OCR_PAGE_SEGMENTATION_MODE) -> OcrOutput:
    """
    把一張圖交給 Tesseract，回傳每個字的文字、信心和位置。

    參數：
        pixels                   OpenCV 的 BGR 陣列（image_files.check_image 的結果），或改良版前處理後的灰階圖
        page_segmentation_mode   版面分析模式；不給就是預設的 3（baseline 用）。改良版傳 6。
    Tesseract 要的是 RGB，所以先轉換顏色順序；除此之外不做任何處理（baseline 不做前處理）。
    """
    version = tesseract_version()
    rgb = cv2.cvtColor(pixels, cv2.COLOR_GRAY2RGB if pixels.ndim == 2 else cv2.COLOR_BGR2RGB)
    try:
        # image_to_data：一次拿到每個字的文字、信心（conf）和位置（left、top、width、height）
        table = pytesseract.image_to_data(
            rgb, lang=OCR_LANGUAGE, config=f"--psm {page_segmentation_mode}",
            timeout=OCR_TIMEOUT_SECONDS, output_type=pytesseract.Output.DICT)
    except pytesseract.TesseractNotFoundError as error:
        raise OcrEngineError("OCR_ENGINE_UNAVAILABLE",
                             "找不到本機 OCR 引擎 Tesseract，請照 README 安裝 5.x 並加入 PATH，再重試。") from error
    except RuntimeError as error:
        # pytesseract 逾時會丟 RuntimeError("Tesseract process timeout")
        raise OcrEngineError("OCR_TIMEOUT", f"OCR 超過 {OCR_TIMEOUT_SECONDS} 秒沒有完成，請稍後重試。") from error

    words = _words_from_table(table)
    return OcrOutput(words=words, raw_text=_join_lines(words), engine_version=version)


def _words_from_table(table: dict[str, list]) -> list[OcrWord]:
    """
    把 Tesseract 的表格輸出整理成 OcrWord 清單。

    Tesseract 的表格每一列是一個版面元素（區塊、段落、行、字都會出現），
    只有「字」那一層才有文字和信心；其他層的 conf 是 -1、text 是空白，這裡跳過。
    """
    words = []
    for index, text in enumerate(table["text"]):
        text = text.strip()
        confidence = float(table["conf"][index])
        if not text or confidence < 0:
            continue
        left, top = int(table["left"][index]), int(table["top"][index])
        width, height = int(table["width"][index]), int(table["height"][index])
        words.append(OcrWord(
            text=text,
            confidence=round(confidence / 100, 4),
            bbox=[left, top, left + width, top + height],
            line_id=(int(table["block_num"][index]), int(table["par_num"][index]), int(table["line_num"][index])),
        ))
    return words


def _join_lines(words: list[OcrWord]) -> str:
    """把字組回文字：同一行用空白接起來，不同行換行（保留 Tesseract 判斷的閱讀順序）。"""
    lines: dict[tuple[int, int, int], list[str]] = {}
    for word in words:
        lines.setdefault(word.line_id, []).append(word.text)
    return "\n".join(" ".join(line) for line in lines.values())
