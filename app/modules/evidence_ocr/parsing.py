"""
M2 把 OCR 讀出的文字整理成結構化欄位：正規化文字、警報碼、讀值、文字區塊（docs/02 第 4.2 節、第 7.1 節）。

在整體流程中的位置：

    ocr_engine.py 讀出一個個字 → 【這個檔案：用固定的正規表示式抽出警報碼和讀值】 → baseline.py 組成 API 回應

baseline 的原則（docs/02 第 7.1、7.2 節）：
  - 只用固定的正規表示式，**不猜、不改字**。例如 OCR 讀成 "E0?" 或 "EO7"（字母 O），
    就是抽不到警報碼（alarm_code = None），絕對不能自己改成 "E07"。
  - 正規化只做「看得出怎麼來的」處理：轉大寫、多個空白／換行合成一個空白。

每個欄位都附上（docs/02 第 3 節第 5 點：每個結構化欄位附信心與影像證據位置）：
  - confidence：組成這個欄位的那幾個字裡，信心「最低」的那一個（保守估計：一個字沒把握，整個欄位就沒把握）
  - 位置：組成這個欄位的那幾個字的外框，原圖像素座標 [x0, y0, x1, y1]（左上到右下），讓覆核的人對照原圖

輸出格式（組長 10/5 確認，baseline 與改良版共用）：
  - alarm_box：只框警報碼那個字（例如 "E07"）；沒有警報碼時是 None
  - readings[].bbox：框整段「SAT 12.4 C」（名稱＋數值＋單位）
  - text_blocks：OCR 讀到的每一行 {text, confidence, bbox}，照閱讀順序；行的信心取該行最低字詞信心；
    沒有讀到任何字時是 []
  - 所有框不能超出圖片（clip_box）；改良版做透視校正後，位置也要映回原圖再輸出
"""

import re
from dataclasses import dataclass, field
from typing import Any

from app.modules.evidence_ocr.ocr_engine import OcrWord

# 解析規則的版本：規則改了就改版號，會寫進 model_version，才分得出結果是哪一版規則產生的
# regex-v2（10/5）：新增 alarm_box、text_blocks
PARSER_VERSION = "regex-v2"

# 文字組合的版本（組長 10/10 第 E 點）：怎麼把字清單組成完整全文 recognized_text、text_blocks。
# text-v1：照閱讀順序，同一行的字用一個空白接、不同行用換行接（跟 Tesseract 原文 raw_text 的組法一樣），
# 改良版的重辨識只在「同一個字的位置」換字，字的數量、順序、行都不變。
TEXT_VERSION = "text-v1"

# 警報碼：畫面上寫成「ALARM E07」。E 加兩位數字，是資料集的自製代碼格式（generate_m2.py）。
# 「ALARM NONE」不會被抽到，alarm_code 就是 None。
ALARM_PATTERN = re.compile(r"\bALARM\s+(E\d{2})\b")
# 單獨一個警報碼的格式（人工修正時檢查用，跟上面抽出來的格式一樣）
ALARM_CODE_FORMAT = re.compile(r"E\d{2}")

# 讀值的名稱和單位（下面的 READING_PATTERN 只認得這些；人工修正時也只能填這些）
READING_NAMES = ("SAT", "RAT", "OAD")
READING_UNITS = ("C", "%")

# 讀值：「SAT 12.4 C」「RAT 22.0 C」「OAD 35 %」
#   名稱：SAT（送風溫度）、RAT（回風溫度）、OAD（外氣風門開度）
#   數值：整數或小數，可以是負數
#   單位：C 或 %；數值和單位之間可以有空白，也可以沒有（OCR 有時會把 "12.4C" 黏在一起）
#   (?=\s|$)：單位後面一定要接空白或結尾，避免把 "CONTROL" 開頭的 C 誤認成單位
READING_PATTERN = re.compile(r"\b(SAT|RAT|OAD)\s+(-?\d+(?:\.\d+)?)\s*(C|%)(?=\s|$)")


@dataclass
class ParsedReading:
    """一個讀值，欄位照 docs/02 第 4.2 節。"""
    name: str
    value: float | int
    unit: str
    confidence: float
    bbox: list[int]

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "value": self.value, "unit": self.unit,
                "confidence": self.confidence, "bbox": self.bbox}


@dataclass
class TextBlock:
    """OCR 讀到的一行文字（docs/02 第 8 節覆核頁的「OCR 區塊」）。"""
    text: str                       # 這一行的字，用空白接起來（保留 OCR 讀到的原樣，不轉大寫）
    confidence: float               # 這一行裡信心最低的字
    bbox: list[int]                 # 這一行所有字的外框

    def as_dict(self) -> dict[str, Any]:
        return {"text": self.text, "confidence": self.confidence, "bbox": self.bbox}


@dataclass
class ParsedText:
    """一張圖解析後的結果。"""
    normalized_text: str = ""
    alarm_code: str | None = None
    alarm_confidence: float | None = None
    alarm_box: list[int] | None = None          # 警報碼那個字的位置；沒有警報碼時是 None
    readings: list[ParsedReading] = field(default_factory=list)
    text_blocks: list[TextBlock] = field(default_factory=list)


def normalize_text(text: str) -> str:
    """正規化：轉大寫，所有空白（含換行、Tab）合成一個空白，去掉頭尾空白。不做其他修改。"""
    return " ".join(text.upper().split())


def parse_words(words: list[OcrWord]) -> ParsedText:
    """
    從 OCR 的字清單抽出警報碼、讀值和文字區塊。

    做法：
      1. 把每個字轉大寫，用一個空白接成一整串文字，同時記下「每個字在這串文字裡從第幾個字元到第幾個字元」。
      2. 用正規表示式在這串文字裡找警報碼和讀值。
      3. 找到之後，用字元位置反查是哪幾個 OCR 字組成的，拿它們的信心和位置。
      4. 另外把同一行的字合成一個文字區塊（build_text_blocks）。
    """
    text, spans = _join_with_spans(words)
    parsed = ParsedText(normalized_text=text, text_blocks=build_text_blocks(words))

    alarm = ALARM_PATTERN.search(text)
    if alarm:
        code_words = _words_in_range(words, spans, alarm.start(1), alarm.end(1))
        parsed.alarm_code = alarm.group(1)
        parsed.alarm_confidence = _lowest_confidence(code_words)
        parsed.alarm_box = _union_box(code_words)

    seen_names = set()
    for match in READING_PATTERN.finditer(text):
        name = match.group(1)
        if name in seen_names:          # 同一個名稱出現兩次，只取第一次（畫面上每個讀值只有一行）
            continue
        seen_names.add(name)
        reading_words = _words_in_range(words, spans, match.start(), match.end())
        parsed.readings.append(ParsedReading(
            name=name,
            value=_to_number(match.group(2)),
            unit=match.group(3),
            confidence=_lowest_confidence(reading_words),
            bbox=_union_box(reading_words),
        ))
    return parsed


def build_text_blocks(words: list[OcrWord]) -> list[TextBlock]:
    """
    把同一行的字合成一個文字區塊，照閱讀順序（OCR 給字的順序）排列。
    「同一行」看 OcrWord.line_id（Tesseract 的區塊、段落、行編號都一樣）。
    """
    lines: dict[tuple[int, int, int], list[OcrWord]] = {}       # dict 會照第一次出現的順序保留
    for word in words:
        if word.text.strip():
            lines.setdefault(word.line_id, []).append(word)
    return [TextBlock(text=" ".join(word.text for word in line),
                      confidence=_lowest_confidence(line),
                      bbox=_union_box(line))
            for line in lines.values()]


def compose_text(words: list[OcrWord]) -> str:
    """
    完整全文（recognized_text，TEXT_VERSION）：每一行的文字用換行接起來。
    直接用 build_text_blocks 的行，所以 recognized_text 跟 text_blocks 一定一致（契約 docs/02 第 4.2 節）。
    """
    return "\n".join(block.text for block in build_text_blocks(words))


def clip_box(box: list[int], width: int, height: int) -> list[int]:
    """
    把框限制在圖片裡面：x 在 0～width、y 在 0～height（組長規則：所有框不能超出圖片）。
    OCR 給的框正常都在圖片內，這裡是保險，避免 OCR 或之後的座標換算算出 -1 或超出邊界的值。
    """
    x0, y0, x1, y1 = box
    return [min(max(x0, 0), width), min(max(y0, 0), height), min(max(x1, 0), width), min(max(y1, 0), height)]


def _join_with_spans(words: list[OcrWord]) -> tuple[str, list[tuple[int, int]]]:
    """
    把字接成一串大寫文字，回傳 (文字, 每個字的字元範圍)。
    例如 ["Alarm", "E07"] → ("ALARM E07", [(0, 5), (6, 9)])
    """
    pieces: list[str] = []                  # 接起來的每一段文字
    spans: list[tuple[int, int]] = []       # 跟 words 一一對應：每個字在整串文字裡的 (開始, 結束)
    position = 0                            # 目前接到第幾個字元
    for word in words:
        piece = normalize_text(word.text)
        if not piece:                       # 空白的字不接進文字裡，位置記成 (-1, -1)
            spans.append((-1, -1))
            continue
        if pieces:
            position += 1                   # 跟前一個字之間隔一個空白
        pieces.append(piece)
        spans.append((position, position + len(piece)))
        position += len(piece)
    return " ".join(pieces), spans


def _words_in_range(words: list[OcrWord], spans: list[tuple[int, int]], start: int, end: int) -> list[OcrWord]:
    """找出字元範圍 [start, end) 裡有用到的字（只要有重疊就算）。"""
    return [word for word, (word_start, word_end) in zip(words, spans)
            if word_start >= 0 and word_start < end and word_end > start]


def _lowest_confidence(words: list[OcrWord]) -> float:
    """幾個字裡最低的信心；沒有字時回 0（理論上不會發生，保險用）。"""
    return min((word.confidence for word in words), default=0.0)


def _union_box(words: list[OcrWord]) -> list[int]:
    """幾個字的外框：最左、最上、最右、最下。"""
    return [min(word.bbox[0] for word in words), min(word.bbox[1] for word in words),
            max(word.bbox[2] for word in words), max(word.bbox[3] for word in words)]


def _to_number(text: str) -> float | int:
    """「12.4」→ 12.4（小數）、「35」→ 35（整數），跟標註資料的格式一致。"""
    return float(text) if "." in text else int(text)
