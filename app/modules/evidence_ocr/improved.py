"""
M2 改良版：品質檢查 → 找螢幕、轉正、增強 → OCR → 結構化解析 → 信心門檻（docs/02 第 7.2 節）。

在整體流程中的位置（跟 baseline.py 輸出同一種格式，router.py 的 OCR 端點改用這個）：

    router.py 收到「辨識這張圖」
        → screen.find_screen        找螢幕四個角（OpenCV：多層門檻＋Canny 找四邊形，挑裡面最像一排排字的）
                                    使用者手動框了螢幕（第 6 步）就改用 screen.screen_from_region，不自動找
                                    （screen_source="manual"、model_version 寫 screen-manual）
        → quality.measure/precheck  空白、模糊、過曝、找不到螢幕（screen_not_found）→ 直接回 needs_recapture，不讀字
        → preprocess.rectify        透視校正、字高統一 40 像素、選灰階通道、必要時去雜訊、拉開對比
        → ocr_engine.run_tesseract  Tesseract 第 6 種版面模式（整塊是排好的文字）
        → dot_matrix                讀值、單位、警報碼那幾個字改用 5×7 點陣模板比對重新認（Tesseract 不認得這種字型）
        → screen.map_box_to_original  OCR 的框用反矩陣映回原圖座標
        → parsing.parse_words       跟 baseline 同一套正規表示式抽警報碼和讀值（不猜、不改字）
        → quality.final_check       讀不到設備關鍵字 → unrelated／needs_recapture；反光太大、字被切到 → needs_recapture
        → _withhold_failed_rereads  點陣模板認不出來的欄位 → 不輸出（gate-v1，不論門檻多少）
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

文字欄位（組長 10/10 第 E 點、10/11 定案；docs/02 第 4.2 節）：
    raw_text         主引擎（Tesseract）原文，不改字、不刪字
    recognized_text  完整全文：主引擎的字清單，被點陣重辨識「採用」的字在同一個位置換掉（字數、順序、行都不變），
                     再照 parsing.compose_text（text-v1）接起來；不會從 alarm_code、readings 拼回
    normalized_text  只對 recognized_text 轉大寫、空白合併
    text_blocks      跟 recognized_text 同一批字、同一種分行；行的信心取最低字信心（採用的字用模板信心）
    tesseract_text   Tesseract 原文；主引擎就是 Tesseract，所以等於 raw_text
    text_source      全文由哪個引擎、版面模式、前處理、重辨識方法、文字組合版本產生
    text_rereads     每個被重辨識的字一筆：原字、候選字、信心、原圖位置、方法版本、在第幾行第幾個字、有沒有採用
    alarm_code、readings 從同一批（重辨識後的）字解析。品質複判（是不是設備畫面）仍看主引擎原文的關鍵字，跟以前一樣。

信心門檻之後的候選（第 D 點）：
    低信心的警報碼、讀值不放進正式欄位；候選值（值、單位、信心、位置）留在 details["withheld"]，
    覆核頁顯示成「需要人工確認」，不放進 API 的 data，未經人工確認不能當正式值。
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

import numpy as np

from app.modules.evidence_ocr import dot_matrix, ocr_engine, preprocess, quality, screen
from app.modules.evidence_ocr.image_files import ImageCheckError, check_image
from app.modules.evidence_ocr.ocr_engine import OcrOutput, OcrWord
from app.modules.evidence_ocr.parsing import (PARSER_VERSION, READING_NAMES, TEXT_VERSION, ParsedText, compose_text,
                                              normalize_text, parse_words)

# 方法名稱：寫進 model_version，跟 baseline（baseline-raw）分開
IMPROVED_NAME = "improved"
# 人工框選螢幕時，model_version 裡「找螢幕」那一段改寫這個（沒有用到自動找螢幕，不能寫它的版本；第 6 步，組長 10/10）
MANUAL_SCREEN_VERSION = "screen-manual"
# 這張照片沒有任何字被重辨識時，model_version 的重辨識那一段寫這個（組長 10/10 第 B 點：照實際設定寫）
NO_REREAD = "reread-none"
# 「不輸出沒把握的值」的把關規則版本（寫進 model_version）。
# gate-v1（2026-10-11，組長 10/11 第 2 點）：點陣模板認不出來的欄位獨立攔下、不輸出，不再只靠信心門檻。
#   之前（c44dbac 以前，沒有版本號）：認不出來只把信心設 0，門檻 0.00 時 0 ≥ 0 會照樣輸出成正式值、status 還是 success。
# gate-v2（2026-10-11，組長 10/11 第 5 點「ALARM NONE 與 E 碼衝突」）：畫面同時讀到「ALARM NONE」和其他警報列
#   （有代碼，或讀不懂）時判成衝突，警報碼不輸出、標 needs_review。之前會輸出那個代碼，或當成「沒有警報」。
# gate-v3（2026-10-13 誤擋修正）：品質判斷標「可能模糊」（quality-v5，issues 有 blur），或第一次沒讀齊、改用平場校正
#   再讀的那次（pre-v5）時，信心低於 MAYBE_BLURRED_MIN_CONFIDENCE 的警報碼、讀值不輸出（不管信心門檻檔設多少）。
GATE_VERSION = "gate-v3"
# 可能模糊或平場校正再讀時，欄位至少要這個信心才輸出。development 這類照片裡：
#   讀錯的值信心最高 0.39（補拍 IMG_7052 的 OAD；同張 SAT 0.05、PHONE-007 貼邊變化圖的警報碼 0.007、RAT 0.09）；
#   讀對、會受影響的值最低 0.53（PHONE-005 平場校正再讀的 OAD；IMG_7052 警報碼 0.70、IMG_7100 讀值 0.83～0.86）。
# 取 0.39 和 0.53 中間。只用 development 定（validation 的信心門檻 thr-v4 是 0.00，這些照片會照樣輸出讀錯的值）。
MAYBE_BLURRED_MIN_CONFIDENCE = 0.46
# 信心門檻檔（calibrate.py 產生；跟程式放在一起，版本跟著 git 走）
THRESHOLDS_FILE = Path(__file__).with_name("improved_thresholds.json")

# ---- 讀字引擎（RTU_OCR_ENGINE；2026-10-14 誤擋修正後的延伸，REPORT 第 11 節）----
# 組長 2026-10-17 定案（acceptance-v002-run1 五條切換條件成立）：**預設 PaddleOCR**，Tesseract 保留作故障備援。
# 沒設（或空白、其他值）：PaddleOCR（paddle_engine.py；要裝在 Paddle 伺服器環境 requirements-paddle-server.txt），
# 沒裝或出錯時整張照片改走 Tesseract（+fallback）。明確設 tesseract：本機 Tesseract（沒裝 Paddle 的電腦用這個）。
# Paddle 一起換成為 Paddle 定的設定：不做點陣模板重認（重認是照 Tesseract 字框設計的，接 Paddle 會切錯字）、
# 讀字前直接擋的模糊門檻 0.30（quality.PADDLE_SCREEN_BLUR_HARD_MIN_SHARPNESS）、門檻檔 PADDLE_THRESHOLDS_FILE、
# 自動找不到螢幕時用整張照片讀到的字推螢幕框（find_screen_by_text）。
OCR_ENGINE_ENV = "RTU_OCR_ENGINE"
PADDLE_THRESHOLDS_FILE = Path(__file__).with_name("improved_thresholds_paddle.json")
# Paddle 模式的品質規則版本：quality-v5 的規則，只有直接擋的模糊門檻 0.40 → 0.30
PADDLE_QUALITY_VERSION = "quality-v5p"
# 自動找不到螢幕、改用整張照片讀到的字推出來的螢幕框（model_version 的找螢幕那一段寫這個）
TEXT_SCREEN_VERSION = "screen-text-v1"
# 整張照片要讀到幾種設備關鍵字（允許差一個字母）才用；字框的最小外接旋轉矩形往外擴的比例（面板比字的範圍大）
TEXT_SCREEN_MIN_ANCHORS = 3
TEXT_SCREEN_EXPAND = (0.15, 0.30)       # (寬, 高)


def ocr_engine_choice() -> str:
    """目前設定的讀字引擎："paddle" 或 "tesseract"。只有明確設 tesseract 才是 Tesseract；沒設、空白或其他值都是預設 Paddle。"""
    return "tesseract" if os.environ.get(OCR_ENGINE_ENV, "").strip().lower() == "tesseract" else "paddle"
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


def _screen_version(screen_source: str) -> str:
    """
    model_version 裡「螢幕從哪來」那一段：自動找螢幕寫 screen.SCREEN_VERSION，人工框選寫 MANUAL_SCREEN_VERSION，
    找不到螢幕、改用字推出螢幕框（只在 run_improved 內部用 "text" 表示）寫 TEXT_SCREEN_VERSION。
    """
    if screen_source == "manual":
        return MANUAL_SCREEN_VERSION
    return TEXT_SCREEN_VERSION if screen_source == "text" else screen.SCREEN_VERSION


def build_model_version(engine_version: str, thresholds: Thresholds,
                        reread_version: str | None = dot_matrix.DOT_MATRIX_VERSION, *,
                        screen_source: str = "auto") -> str:
    """
    model_version 包含方法、每一段的版本、OCR 引擎、重辨識、文字組合、解析規則、把關規則與門檻版本
    （docs/02 第 4.2 節、第 7.2 節第 6 點）。

    reread_version：這張照片實際有沒有重辨識。run_improved 照實際傳（沒有就傳 None → 寫 reread-none）；
    不傳＝管線設定（calibrate.py 記「門檻是在哪一版管線選的」用）。
    screen_source："manual"（人工框選螢幕，第 6 步）時，找螢幕那一段寫 screen-manual，看版本就分得出來。
    """
    # 品質規則版本跟著引擎：Paddle 模式的模糊門檻不同（PADDLE_QUALITY_VERSION）
    quality_version = PADDLE_QUALITY_VERSION if engine_version.startswith("paddleocr") else quality.QUALITY_VERSION
    return "+".join([IMPROVED_NAME, _screen_version(screen_source), quality_version,
                     preprocess.PREPROCESS_VERSION, engine_version,
                     # 版面模式只有 Tesseract 有：PaddleOCR 短試（主引擎是 Paddle）時不寫 psm6，照實際設定
                     *([] if engine_version.startswith("paddleocr") else [f"psm{ocr_engine.IMPROVED_PAGE_SEGMENTATION_MODE}"]),
                     reread_version or NO_REREAD, TEXT_VERSION, PARSER_VERSION, GATE_VERSION, thresholds.version])


def _default_ocr(image: np.ndarray) -> OcrOutput:
    """改良版用的 OCR：本機 Tesseract、版面模式 6。"""
    return ocr_engine.run_tesseract(image, page_segmentation_mode=ocr_engine.IMPROVED_PAGE_SEGMENTATION_MODE)


def _empty_data(evidence_id: str, sha256: str, report: quality.QualityReport,
                screen_region: list[list[int]] | None, screen_source: str) -> dict[str, Any]:
    """被品質檢查擋下時的欄位（docs/02 第 5.3 節：alarm_code=null、readings=[]）。"""
    return {
        "evidence_id": evidence_id,
        "sha256": sha256,
        "quality_status": report.status,
        "quality_issues": report.issues,
        "screen_region": screen_region,
        "screen_source": screen_source,
        # 沒有保留文字：文字全空、沒有 Tesseract 原文、沒有來源（docs/02 第 5.3 節）
        "raw_text": "",
        "recognized_text": "",
        "normalized_text": "",
        "tesseract_text": None,
        "text_source": None,
        "text_rereads": [],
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
                    bbox=_map_box(word.bbox, inverse, width, height))
            for word in words]


def word_boxes(words: list[OcrWord], quads: list[list[list[int]]] | None = None) -> list[dict[str, Any]]:
    """
    每個字在原圖上的位置，存進 OCR 紀錄的追溯細節（details.word_boxes；不放進 API 回應，契約欄位不變）。
    line 是這個字在 text_blocks 的第幾行（跟 parsing.build_text_blocks 一樣，用 line_id 第一次出現的順序編號）。
    quads（選填，跟 words 一一對應）：每個字的斜四邊形（screen.map_quad_to_original），覆核頁畫框用。

    用途：覆核頁推測「模型沒讀出值的那一格」在哪裡（views._line_hint）。斜拍時，整行映回原圖會變成斜的平行四邊形，
    存下來的直立外框被斜度撐得很高；每個字很短，映回去幾乎不會斜，合起來才貼得住那一段字（第 6 步實測 PHONE-007 發現）。
    """
    order: dict[tuple[int, int, int], int] = {}
    boxes = []
    for index, word in enumerate(words):
        if not word.text.strip():
            continue
        line = order.setdefault(word.line_id, len(order))
        item = {"text": word.text, "bbox": word.bbox, "line": line}
        if quads is not None:
            item["quad"] = quads[index]
        boxes.append(item)
    return boxes


def _word_quads(words: list[OcrWord], inverse: np.ndarray, width: int, height: int) -> list[list[list[int]]]:
    """每個字在原圖上的斜四邊形（words 是轉正圖上的字；先扣掉補邊，再四個角各自映回原圖）。"""
    return [screen.map_quad_to_original(preprocess.unpad_box(word.bbox), inverse, width, height) for word in words]
def _map_box(box: list[int], inverse: np.ndarray, width: int, height: int) -> list[int]:
    """一個框從「轉正後的圖」映回原圖座標（先扣掉補邊，再用反矩陣轉換）。"""
    return screen.map_box_to_original(preprocess.unpad_box(box), inverse, width, height)


def word_positions(words: list[OcrWord]) -> list[dict[str, int]]:
    """
    每個字在 text_blocks（recognized_text）的位置 {"line": 第幾行, "word": 該行第幾個字}，都從 0 起算。
    分行跟 parsing.build_text_blocks 一樣：照第一次出現的順序，line_id 相同算同一行。
    """
    line_numbers: dict[tuple[int, int, int], int] = {}
    counts: dict[tuple[int, int, int], int] = {}
    positions = []
    for word in words:
        line = line_numbers.setdefault(word.line_id, len(line_numbers))
        positions.append({"line": line, "word": counts.get(word.line_id, 0)})
        counts[word.line_id] = counts.get(word.line_id, 0) + 1
    return positions


def build_text_fields(output: OcrOutput, reread_words: list[OcrWord], reread_log: list[dict[str, Any]],
                      inverse: np.ndarray, width: int, height: int) -> dict[str, Any]:
    """
    組出文字欄位（docs/02 第 4.2 節；text_blocks 由呼叫的地方從同一批字放進去）：
        raw_text                  主引擎原文（Tesseract 或 Paddle），不改字
        tesseract_text            主引擎是 Tesseract 時等於 raw_text，否則 None
        recognized_text           重辨識（或 Paddle 形近字修正）後的字清單照 text-v1 接起來（只換了同一個位置的字）
        normalized_text           只對 recognized_text 正規化
        text_source               引擎、版面模式、前處理、重辨識方法（這張沒有重辨識是 None）、文字組合版本
        text_rereads              reread_fields（或 paddle_engine.fix_field_words）的紀錄：框映回原圖、方法版本、在第幾行第幾個字
    """
    recognized_text = compose_text(reread_words)
    positions = word_positions(reread_words)
    rereads = [{"field": item["field"], "engine_text": item["engine_text"],
                "engine_confidence": item["engine_confidence"], "candidate_text": item["candidate_text"],
                "confidence": item["confidence"], "bbox": _map_box(item["bbox"], inverse, width, height),
                "method": item.get("method", dot_matrix.DOT_MATRIX_VERSION), "position": positions[item["index"]],
                "adopted": item["adopted"]}
               for item in reread_log]
    is_tesseract = output.engine_version.startswith("tesseract")
    return {
        "raw_text": output.raw_text,
        "recognized_text": recognized_text,
        "normalized_text": normalize_text(recognized_text),
        "tesseract_text": output.raw_text if is_tesseract else None,
        "text_source": {"engine": output.engine_version,
                        # 版面模式只有 Tesseract 有；PaddleOCR 短試（主引擎換成 Paddle）時寫 None，不標成 psm6
                        "engine_mode": f"psm{ocr_engine.IMPROVED_PAGE_SEGMENTATION_MODE}" if is_tesseract else None,
                        "preprocess": preprocess.PREPROCESS_VERSION,
                        # 這張實際用到的重辨識／修正方法（點陣重認 dotmatrix-v4、Paddle 形近字修正 fieldfix-v1）；沒有是 None
                        "reread": "+".join(sorted({item["method"] for item in rereads})) or None,
                        "composer": TEXT_VERSION},
        "text_rereads": rereads,
    }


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
    模板認不出來（切字失敗、不符合格式）時，文字保留 Tesseract 的（沒採用），但信心設成 0：
    Tesseract 對這種字型的信心不可信，寧可交給信心門檻擋下、請人工確認。
    回傳 (換過的字清單, 每個重新認的字的紀錄)。words 本身不會被改。

    紀錄每一筆（改良版再轉成 data.text_rereads，框映回原圖、補上方法版本和行列位置）：
        field             哪個欄位的哪個部分，例如 "alarm_code"、"SAT.value"、"SAT.unit"、"OAD.name"
        index             第幾個字（words 的索引）
        engine_text、engine_confidence   主引擎原本讀到的字和信心
        candidate_text    模板認出的候選字；認不出來是 None
        confidence        這個字之後用的信心（採用＝模板的把握度；沒採用＝0）
        bbox              這個字的框（傳進來的 image 的座標）
        adopted           有沒有換進全文
    """
    result = list(words)
    log: list[dict[str, Any]] = []

    def record(index: int, field_name: str, reading: dot_matrix.TokenReading) -> None:
        """把模板的結果寫回第 index 個字（認不出來就保留原字、信心 0），並記一筆紀錄。"""
        word = words[index]
        adopted = reading.text is not None
        confidence = round(reading.confidence, 4) if adopted else 0.0
        result[index] = OcrWord(text=reading.text if adopted else word.text, confidence=confidence,
                                bbox=word.bbox, line_id=word.line_id)
        log.append({"field": field_name, "index": index, "engine_text": word.text,
                    "engine_confidence": word.confidence, "candidate_text": reading.text, "confidence": confidence,
                    "bbox": list(word.bbox), "adopted": adopted})

    def replace(index: int, field_name: str, reader, pitch: float | None) -> None:
        record(index, field_name, reader(_crop(image, words[index].bbox), pitch))

    # 修正 1：名稱也用模板比對。Tesseract 讀出的短字（2～4 個字元）不是關鍵字、後面同一行還有字時，
    # 裁出來看是不是 SAT／RAT／OAD（例如 OAD 被讀成 0AD）；是的話換成那個名稱，下面就會接著重認它的數值和單位
    for index, word in enumerate(words):
        has_next = index + 1 < len(words) and words[index + 1].line_id == word.line_id
        if has_next and 2 <= len(word.text) <= 4 and word.text.upper() not in ANCHOR_WORDS:
            # 只有認出是名稱才換、才記（其他短字例如 RTU、UNIT 不是欄位，維持原字、不記）
            reading = dot_matrix.read_name(_crop(image, word.bbox))
            if reading.text is not None:
                record(index, f"{reading.text}.name", reading)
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


def _one_edit_apart(a: str, b: str) -> bool:
    """兩個字是不是只差一個字母（換掉、多一個或少一個）。"""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long = (a, b) if len(a) < len(b) else (b, a)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def count_near_anchor_words(normalized_text: str) -> int:
    """
    讀到幾個「不同的」設備關鍵字，允許差一個字母（ALARN、ALAM 算 ALARM，QAD 算 OAD）。quality-v5「可能模糊」的照片用：
    輕微晃動時 Tesseract 常讀錯關鍵字的一個字母，但字確實在、也讀得出大部分。
    每個讀到的字只算一個關鍵字（OAT 跟 SAT、RAT 都只差一個字母，只算其中一個），完全一樣的先配。
    """
    tokens = [token for token in normalized_text.split() if 2 <= len(token) <= 6]
    unused = set(ANCHOR_WORDS)
    for token in sorted(tokens, key=lambda token: token not in ANCHOR_WORDS):
        match = next((anchor for anchor in sorted(unused) if _one_edit_apart(token, anchor)), None)
        if match is not None:
            unused.discard(match)
    return len(ANCHOR_WORDS) - len(unused)


def _withhold_failed_rereads(parsed: ParsedText,
                             reread_log: list[dict[str, Any]]) -> tuple[list[str], list[dict[str, Any]]]:
    """
    把關規則 gate-v1（組長 10/11 第 2 點）：點陣模板認不出來的欄位，不輸出成正式值，跟信心門檻無關。
    直接修改 parsed（把那個欄位拿掉），回傳 (給使用者的提醒, 沒輸出的欄位清單)。

    為什麼要獨立攔：模板認不出來時，那個字保留主引擎原字、信心設 0（reread_fields）。原本靠信心門檻擋，
    但用 validation 選出的門檻是 0.00，0 ≥ 0 就照樣輸出、status 還是 success（c44dbac 重現）。
    主引擎對點陣字型的字不可信（0 讀成 8、3 讀成 S），所以模板認不出來就交人工，不論門檻是多少。

    對應方式：紀錄的 field 是 "alarm_code" → 警報碼；"SAT.value"、"SAT.unit" → 讀值 SAT（名稱的重認只有認出來才記，
    不會失敗）。畫面上每種欄位只有一行，所以用欄位名稱對應。
    主引擎原字、解析出的候選值留在 withheld（reason = reread_failed），覆核頁顯示「需要人工確認」；
    完整全文和 text_rereads 照樣保留。這些欄位不是信心門檻的候選（calibrate.py 不會拿它們選門檻）。
    """
    failed: dict[str, dict[str, Any]] = {}
    for item in reread_log:
        if not item["adopted"]:
            failed.setdefault(item["field"].split(".")[0], item)       # "SAT.value" → "SAT"
    warnings: list[str] = []
    withheld: list[dict[str, Any]] = []

    if "alarm_code" in failed and parsed.alarm_code is not None:
        withheld.append({"field": "alarm_code", "reason": "reread_failed",
                         "engine_text": failed["alarm_code"]["engine_text"],
                         "candidate": {"value": parsed.alarm_code, "confidence": parsed.alarm_confidence,
                                       "bbox": parsed.alarm_box}})
        warnings.append(f"警報碼那個字點陣模板認不出來（主引擎讀成 {failed['alarm_code']['engine_text']}），"
                        "未輸出，請人工對照原圖確認。")
        parsed.alarm_code, parsed.alarm_confidence, parsed.alarm_box = None, None, None

    kept = []
    for reading in parsed.readings:
        if reading.name in failed:
            withheld.append({"field": reading.name, "reason": "reread_failed",
                             "engine_text": failed[reading.name]["engine_text"], "candidate": reading.as_dict()})
            warnings.append(f"{reading.name} 的數值或單位點陣模板認不出來（主引擎讀成 "
                            f"{failed[reading.name]['engine_text']}），未輸出，請人工對照原圖輸入。")
        else:
            kept.append(reading)
    parsed.readings = kept
    return warnings, withheld


def _apply_thresholds(parsed: ParsedText, thresholds: Thresholds,
                      already_withheld: frozenset[str] = frozenset()) -> tuple[list[str], list[dict[str, Any]]]:
    """
    套用信心門檻與解析衝突檢查，直接修改 parsed（把不輸出的欄位拿掉）。
    回傳 (給使用者的提醒, 沒輸出的欄位清單)。

    警報碼不輸出的情況：
      1. 信心低於門檻（docs/02 第 7.2 節第 4 點）
      2. 畫面有「ALARM」但後面不是格式正確的代碼、也不是 NONE（例如 "ALARM E@?"）→ 讀不懂，不能猜
      3. 根本沒讀到「ALARM」那一行 → 不知道有沒有警報，不能當成「沒有警報」
      4. 讀到兩個以上不同的警報碼 → 解析衝突（docs/02 第 7.2 節第 4 點）
      5. 同時讀到「ALARM NONE」和其他警報列（有代碼或讀不懂）→ 衝突（gate-v2）
    讀值不輸出的情況：信心低於門檻；或畫面有讀值名稱（例如 SAT）但數值、單位讀不懂。
    already_withheld：前面的把關規則（_withhold_failed_rereads）已經攔下的欄位，這裡不重複記成「讀不懂」。
    """
    text = parsed.normalized_text
    warnings: list[str] = []
    withheld: list[dict[str, Any]] = []

    # ---- 警報碼 ----
    codes = set(re.findall(r"\bALARM\s+(E\d{2})\b", text))
    # gate-v2：「ALARM NONE」跟其他警報列（有代碼、或讀不懂的字）同時出現 → 畫面互相矛盾，不輸出、交人工
    has_none = bool(ALARM_NONE_PATTERN.search(text))
    other_alarm_words = {word for word in re.findall(r"\bALARM\s+(\S+)", text) if word != "NONE"}
    none_conflict = has_none and bool(other_alarm_words)
    if parsed.alarm_code is not None:
        if len(codes) > 1 or none_conflict:
            candidates = sorted(codes | other_alarm_words | ({"NONE"} if has_none else set()))
            withheld.append({"field": "alarm_code", "reason": "conflict", "candidates": candidates})
            warnings.append(_conflict_warning(candidates, none_conflict))
        elif parsed.alarm_confidence < thresholds.alarm_code:
            # 第 D 點：候選留給覆核頁顯示「需要人工確認」，不當正式值
            withheld.append({"field": "alarm_code", "reason": "low_confidence",
                             "confidence": parsed.alarm_confidence, "threshold": thresholds.alarm_code,
                             "candidate": {"value": parsed.alarm_code, "confidence": parsed.alarm_confidence,
                                           "bbox": parsed.alarm_box}})
            warnings.append(f"警報碼的辨識信心 {parsed.alarm_confidence:.2f} 低於門檻 {thresholds.alarm_code:.2f}，"
                            "未輸出，請人工對照原圖輸入。")
        if withheld:
            parsed.alarm_code, parsed.alarm_confidence, parsed.alarm_box = None, None, None
    elif "alarm_code" in already_withheld:
        pass                                    # 已經被把關規則攔下（原因、提醒都記過了）
    elif none_conflict:                         # 有「ALARM NONE」，但另一行的警報代碼讀不懂：不能當成沒有警報
        candidates = sorted(other_alarm_words | {"NONE"})
        withheld.append({"field": "alarm_code", "reason": "conflict", "candidates": candidates})
        warnings.append(_conflict_warning(candidates, True))
    elif ALARM_WORD_PATTERN.search(text) and not has_none:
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
                             "confidence": reading.confidence, "threshold": thresholds.reading,
                             "candidate": reading.as_dict()})
            warnings.append(f"{reading.name} 的辨識信心 {reading.confidence:.2f} 低於門檻 {thresholds.reading:.2f}，"
                            "未輸出，請人工對照原圖輸入。")
        else:
            kept.append(reading)
    parsed.readings = kept
    output_names = {reading.name for reading in parsed.readings}
    seen_names = set(text.split()) & set(READING_NAMES)
    for name in sorted(seen_names - output_names - {item["field"] for item in withheld} - already_withheld):
        withheld.append({"field": name, "reason": "unparseable"})
        warnings.append(f"讀到 {name} 但數值或單位讀不懂，未輸出，請人工對照原圖輸入。")
    return warnings, withheld


def _conflict_warning(candidates: list[str], none_conflict: bool) -> str:
    """警報碼衝突時給人看的提醒（不輸出警報碼，請人工對照原圖）。"""
    listed = "、".join(candidates)
    if none_conflict:
        return f"畫面上同時讀到「ALARM NONE」和其他警報列（{listed}），互相矛盾，未輸出警報碼，請人工對照原圖確認。"
    return f"畫面上讀到不只一個警報碼（{listed}），未輸出，請人工對照原圖確認。"


def _needs_text_screen(report: quality.QualityReport) -> bool:
    """自動找螢幕失敗的樣子：找不到螢幕、判成非設備畫面，或要重拍但沒列原因（讀不到設備關鍵字）。"""
    return (report.status == "unrelated" or "screen_not_found" in report.issues
            or (report.status == "needs_recapture" and not report.issues))


def find_screen_by_text(pixels: np.ndarray, read: OcrFunction | None = None) -> np.ndarray | None:
    """
    自動找不到螢幕時的備援（Paddle 模式）：整張照片讀字，讀到 TEXT_SCREEN_MIN_ANCHORS 種以上設備關鍵字（允許差一個字母）時，
    用所有字框的最小外接旋轉矩形往外擴 TEXT_SCREEN_EXPAND 當螢幕框（原圖座標，已經過 screen.check_manual_region）；
    讀不到、或框不合格就回 None。

    development：螢幕只占照片約 0.6% 的 PHONE-003 變暗、輕微模糊版，自動找螢幕失敗，用這個救回；
    非設備照片（會議室門牌只讀到 MEETING ROOM）、塑膠袋蓋住的負例（只讀到鍵盤的字）都不到 3 種關鍵字，照樣擋下。
    """
    import cv2
    if read is None:
        from app.modules.evidence_ocr import paddle_engine
        try:
            output = paddle_engine.whole_photo_reader()(pixels)
        except Exception as error:      # Paddle 壞了 → 交給 run_improved 整張改走 Tesseract（組長 10/14 第 1 點）
            raise PaddleFailure(f"{type(error).__name__}: {error}") from error
    else:
        try:
            output = read(pixels)
        except Exception:       # 測試或實驗傳進來的讀字函式出錯：不影響原本的結果（照舊要求重拍）
            return None
    if count_near_anchor_words(" ".join(word.text for word in output.words).upper()) < TEXT_SCREEN_MIN_ANCHORS:
        return None
    points = np.float32([[x, y] for word in output.words
                         for x, y in ((word.bbox[0], word.bbox[1]), (word.bbox[2], word.bbox[1]),
                                      (word.bbox[2], word.bbox[3]), (word.bbox[0], word.bbox[3]))])
    (cx, cy), (w, h), angle = cv2.minAreaRect(points)
    if w < h:                                   # 讓長邊當寬（文字行是橫的）
        w, h, angle = h, w, angle + 90
    box = cv2.boxPoints(((cx, cy), (w * (1 + TEXT_SCREEN_EXPAND[0]), h * (1 + TEXT_SCREEN_EXPAND[1])), angle))
    height, width = pixels.shape[:2]
    try:
        return screen.check_manual_region(np.clip(box, [0, 0], [width, height]).tolist(), width, height)
    except screen.ManualRegionError:
        return None


class PaddleFailure(Exception):
    """Paddle 讀字時出的錯（訊息是原本例外的類別和內容）。run_improved 收到就整張照片改走 Tesseract 的完整管線。"""


@dataclass
class EngineSetup:
    """
    一次辨識用的讀字引擎，和跟著引擎走的設定（Tesseract、Paddle 各一組，見 _tesseract_setup、_paddle_setup）。

    read_text       讀字函式（轉正後的圖 → OcrOutput）
    reread          要不要用點陣模板重新認警報碼、讀值（Tesseract 才做）
    field_fix       要不要做讀值名稱、單位的形近字修正（Paddle 才做，paddle_engine.fix_field_words）
    hard_floor      讀字前直接擋的模糊門檻
    thresholds      信心門檻
    engine_version  讀字前就被擋下（沒有讀字）時，model_version 的引擎那一段要寫什麼（用到才查，所以是函式）
    text_screen     自動找不到螢幕時，要不要用整張照片讀到的字推螢幕框（Paddle 才做）
    """
    read_text: OcrFunction
    reread: bool
    field_fix: bool
    hard_floor: float
    thresholds: Thresholds
    engine_version: Callable[[], str]
    text_screen: bool


def _tesseract_version_or_unknown() -> str:
    """本機 Tesseract 的版本；查不到（沒裝）就寫 tesseract-unknown。"""
    try:
        return ocr_engine.tesseract_version()
    except ocr_engine.OcrEngineError:
        return "tesseract-unknown"


def _tesseract_setup(ocr: OcrFunction | None, thresholds: Thresholds | None, reread: bool,
                     fallback: bool = False) -> EngineSetup:
    """
    Tesseract 管線的設定（RTU_OCR_ENGINE=tesseract，或 Paddle 出錯時的備援；跟以前完全一樣）。
    ocr：測試換成假的讀字函式時傳進來（版本寫 ocr-injected）；不給就用本機 Tesseract（版面模式 6）。
    fallback：Paddle 出錯、退回這條管線時為 True → 引擎版本後面加 "+fallback"（model_version、text_source.engine 都看得出來）。
    """
    tag = "+fallback" if fallback else ""

    def read_text(image: np.ndarray) -> OcrOutput:
        # 執行時才找 _default_ocr（測試會把它換成假的）
        output = (ocr or _default_ocr)(image)
        return replace(output, engine_version=output.engine_version + tag) if fallback else output

    def engine_version() -> str:
        return "ocr-injected" if ocr is not None else _tesseract_version_or_unknown() + tag

    return EngineSetup(read_text=read_text, reread=reread, field_fix=False,
                       hard_floor=quality.SCREEN_BLUR_HARD_MIN_SHARPNESS,
                       thresholds=thresholds or load_thresholds(),
                       engine_version=engine_version, text_screen=False)


def _paddle_setup(thresholds: Thresholds | None) -> EngineSetup:
    """
    Paddle 管線的設定（預設；RTU_OCR_ENGINE 沒設或設 paddle）：不做點陣重認、做形近字修正、模糊門檻 0.30、Paddle 門檻檔、找不到螢幕時用字推螢幕框。
    Paddle 讀字出任何錯都轉成 PaddleFailure，讓 run_improved 整張改走 Tesseract。
    """
    from app.modules.evidence_ocr import paddle_engine
    reader = paddle_engine.default_reader()

    def read_text(image: np.ndarray) -> OcrOutput:
        try:
            output = reader(image)
        except Exception as error:   # Paddle 任何錯誤（沒裝、模型壞了、推論出錯）都改走 Tesseract，不讓辨識中斷
            raise PaddleFailure(f"{type(error).__name__}: {error}") from error
        # 形近字修正在 _run_pipeline 做；它是 Paddle 管線的固定設定，版本寫在引擎那一段（跟門檻檔記的管線一樣）
        return replace(output, engine_version=f"{output.engine_version}+{paddle_engine.FIELD_FIX_VERSION}")

    return EngineSetup(read_text=read_text, reread=False, field_fix=True,
                       hard_floor=quality.PADDLE_SCREEN_BLUR_HARD_MIN_SHARPNESS,
                       thresholds=thresholds or load_thresholds(PADDLE_THRESHOLDS_FILE),
                       engine_version=paddle_engine.configured_version, text_screen=True)


def run_improved(pixels: np.ndarray, *, evidence_id: str, sha256: str, ocr: OcrFunction | None = None,
                 thresholds: Thresholds | None = None, screen_region: np.ndarray | None = None,
                 reread: bool = True) -> ImprovedResult:
    """
    對一張圖跑改良版，回傳契約第 4.2 節的欄位。流程見檔案開頭。

    參數：
        pixels       解碼後的圖片（OpenCV BGR 陣列，已依 EXIF 轉正）
        evidence_id  這張圖的證據編號，原樣放進結果
        sha256       原檔的雜湊，原樣放進結果
        ocr          讀字用的函式；不給就用本機 Tesseract（版面模式 6）。測試時可以換成假的。
        thresholds   信心門檻；不給就讀門檻檔（Tesseract：improved_thresholds.json；Paddle：PADDLE_THRESHOLDS_FILE）。
                     calibrate.py 傳 NO_THRESHOLDS 量原始結果。
        screen_region  人工框的螢幕四個角（原圖座標，已經過 screen.check_manual_region）。給了就不自動找螢幕，
                     直接用這個範圍；後面的品質檢查、轉正、OCR、門檻完全一樣（框了還是模糊，照樣判重拍）。
                     結果的 screen_source 是 "manual"、model_version 寫 screen-manual；不給就是 "auto"。
        reread       要不要用點陣模板重新認警報碼、讀值（預設要）。Paddle 模式一律不重認。

    讀字引擎：ocr 沒給時看環境變數 RTU_OCR_ENGINE（見 OCR_ENGINE_ENV）；預設 Paddle 和它的設定，明確設 tesseract 才用 Tesseract。
    Paddle 出錯（組長 10/14 第 1 點）：整張照片從頭改走 Tesseract 的完整管線（點陣重認、Tesseract 的模糊門檻和信心門檻、
    同一個人工框），引擎版本加 "+fallback"，details["engine_fallback"] 記原本要用的 Paddle 版本和錯誤。

    OCR 引擎不能用或逾時，會丟 ocr_engine.OcrEngineError，由 router 轉成「可以重試」的錯誤。
    """
    if ocr is None and ocr_engine_choice() == "paddle":
        started = time.perf_counter()
        try:
            return _run_pipeline(pixels, _paddle_setup(thresholds), evidence_id=evidence_id, sha256=sha256,
                                 screen_region=screen_region)
        except PaddleFailure as failure:
            from app.modules.evidence_ocr import paddle_engine
            result = _run_pipeline(pixels, _tesseract_setup(None, thresholds, reread=True, fallback=True),
                                   evidence_id=evidence_id, sha256=sha256, screen_region=screen_region)
            result.details["engine_fallback"] = {"from": paddle_engine.configured_version(), "error": str(failure)}
            result.processing_ms = round((time.perf_counter() - started) * 1000)      # 含 Paddle 失敗前花的時間
            return result
    return _run_pipeline(pixels, _tesseract_setup(ocr, thresholds, reread), evidence_id=evidence_id, sha256=sha256,
                         screen_region=screen_region)


def _run_pipeline(pixels: np.ndarray, setup: EngineSetup, *, evidence_id: str, sha256: str,
                  screen_region: np.ndarray | None, text_screen: bool = False) -> ImprovedResult:
    """
    用 setup 的引擎和設定跑一次改良版（參數意思見 run_improved）。
    text_screen：screen_region 是 find_screen_by_text 推出來的（不是人工框）→ screen_source 照樣寫 auto，
                 model_version 的找螢幕那一段寫 TEXT_SCREEN_VERSION。
    Paddle 出錯時丟 PaddleFailure（含推螢幕框那次），由 run_improved 接住、改走 Tesseract。
    """
    thresholds = setup.thresholds
    started = time.perf_counter()
    height, width = pixels.shape[:2]

    def text_screen_fallback(result: ImprovedResult, report: quality.QualityReport) -> ImprovedResult:
        """Paddle 模式、自動找螢幕失敗時：用整張照片讀到的字推螢幕框，再辨識一次；推不出來就照原本的結果。"""
        if not setup.text_screen or screen_label != "auto" or not _needs_text_screen(report):
            return result
        quad = find_screen_by_text(pixels)
        if quad is None:
            return result
        second = _run_pipeline(pixels, setup, evidence_id=evidence_id, sha256=sha256, screen_region=quad,
                               text_screen=True)
        second.processing_ms = round((time.perf_counter() - started) * 1000)      # 含第一次的總時間
        return second

    # ---- 1. 找螢幕（或用人工框的範圍）、量品質；明顯不能用的直接擋下（不讀字）----
    screen_source = "manual" if screen_region is not None else "auto"
    screen_label = "text" if text_screen else screen_source          # model_version 用（推出來的螢幕框另外標）
    if text_screen:
        screen_source = "auto"
    found = screen.screen_from_region(pixels, screen_region) if screen_region is not None else screen.find_screen(pixels)
    metrics = quality.measure(pixels, found)
    screen_region = screen.clip_quad(found.quad, width, height) if found.quad is not None else None
    report = quality.precheck(metrics, setup.hard_floor)
    if report is not None:
        return text_screen_fallback(_rejected(evidence_id, sha256, report, screen_region, screen_source, None,
                                              thresholds, setup.engine_version, started, screen_label=screen_label),
                                    report)

    # ---- 2. 轉正、增強、OCR；框映回原圖 ----
    read_text = setup.read_text
    rectified = preprocess.rectify(pixels, found.quad, found.char_height)
    output = read_text(rectified.image)
    # 主引擎原文的字：只拿來做品質複判（數設備關鍵字，跟改 E 點之前一樣，判斷結果不變）
    engine_text = parse_words(_map_words(output.words, rectified.inverse, width, height))
    # pre-v5（10/13 誤擋修正）：設備關鍵字沒讀齊、這次又沒做平場校正 → 強制平場校正再讀一次，關鍵字比較多才換
    # （補拍的正常照片：轉正圖很清楚，但背景有明暗漸層，Tesseract 只讀到標題；平場校正後關鍵字全讀到）
    if not rectified.params["flat_field"] and count_anchor_words(engine_text.normalized_text) < len(ANCHOR_WORDS):
        retry = preprocess.rectify(pixels, found.quad, found.char_height, force_flat_field=True)
        retry_output = read_text(retry.image)
        retry_text = parse_words(_map_words(retry_output.words, retry.inverse, width, height))
        if count_anchor_words(retry_text.normalized_text) > count_anchor_words(engine_text.normalized_text):
            rectified, output, engine_text = retry, retry_output, retry_text
            rectified.params["flat_field_retry"] = True
    # 點陣重辨識（Tesseract）或形近字修正（Paddle）：同一個位置換字；完整全文、文字區塊、警報碼、讀值都從這批字來，
    # raw_text 保留主引擎原文
    if setup.reread:
        reread_words, reread_log = reread_fields(rectified.image, output.words)
    elif setup.field_fix:
        from app.modules.evidence_ocr import paddle_engine
        reread_words, reread_log = paddle_engine.fix_field_words(output.words)
    else:
        reread_words, reread_log = list(output.words), []
    words = _map_words(reread_words, rectified.inverse, width, height)
    # 每個字的斜四邊形（覆核頁畫斜框用，第 6 步）；重辨識只換字、不換位置，所以用同一批字的框
    quads = _word_quads(reread_words, rectified.inverse, width, height)
    parsed = parse_words(words)
    text_fields = build_text_fields(output, reread_words, reread_log, rectified.inverse, width, height)
    text_fields["text_blocks"] = [block.as_dict() for block in parsed.text_blocks]
    # model_version 的重辨識那一段只記點陣重認（形近字修正是 Paddle 管線的固定設定，寫在引擎那一段）
    reread_version = dot_matrix.DOT_MATRIX_VERSION if setup.reread and reread_log else None

    # ---- 3. 讀完字再判一次品質（是不是設備畫面、反光、裁切、字太小）----
    report = quality.final_check(metrics, count_anchor_words(engine_text.normalized_text),
                                 count_near_anchor_words(engine_text.normalized_text), setup.hard_floor)
    if report.status != "readable":
        return text_screen_fallback(_rejected(evidence_id, sha256, report, screen_region, screen_source,
                                              (output, text_fields, rectified, words, quads), thresholds,
                                              setup.engine_version, started, reread_version, screen_label=screen_label),
                                    report)

    # ---- 4. 把關：模板認不出來的欄位先攔下（gate-v1，跟門檻無關）；再套信心門檻、解析衝突 ----
    gate_warnings, withheld = _withhold_failed_rereads(parsed, reread_log)
    # 門檻的候選＝把關之後、套門檻之前的欄位（calibrate.py 選門檻用）
    candidates = {"alarm_code": parsed.alarm_code, "alarm_confidence": parsed.alarm_confidence,
                  "readings": [reading.as_dict() for reading in parsed.readings]}
    applied = thresholds
    if "blur" in report.issues or rectified.params.get("flat_field_retry"):
        # gate-v3：可能模糊、或平場校正再讀的照片，信心門檻至少用 MAYBE_BLURRED_MIN_CONFIDENCE（版本字串照舊寫門檻檔的版本）
        applied = replace(thresholds, alarm_code=max(thresholds.alarm_code, MAYBE_BLURRED_MIN_CONFIDENCE),
                          reading=max(thresholds.reading, MAYBE_BLURRED_MIN_CONFIDENCE))
    threshold_warnings, threshold_withheld = _apply_thresholds(
        parsed, applied, frozenset(item["field"] for item in withheld))
    threshold_warnings = gate_warnings + threshold_warnings
    withheld += threshold_withheld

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
        "screen_source": screen_source,
        **text_fields,
        "alarm_code": parsed.alarm_code,
        "alarm_box": parsed.alarm_box,
        "readings": [reading.as_dict() for reading in parsed.readings],
        "field_confidence": field_confidence,
        "review_status": "unreviewed",
    }
    return ImprovedResult(
        data=data,
        status="needs_review" if withheld else "success",
        confidence=_overall_confidence(field_confidence),
        model_version=build_model_version(output.engine_version, thresholds, reread_version, screen_source=screen_label),
        processing_ms=round((time.perf_counter() - started) * 1000),
        warnings=report.advice + threshold_warnings,
        details={"screen_source": screen_source, "quality_metrics": report.metrics.as_dict(), "preprocess": rectified.params,
                 "word_boxes": word_boxes(words, quads),
                 "screen_candidates": found.candidates, "withheld": withheld,
                 "thresholds": {"alarm_code": thresholds.alarm_code, "reading": thresholds.reading}},
        candidates=candidates,
    )


def _rejected(evidence_id: str, sha256: str, report: quality.QualityReport, screen_region: list[list[int]] | None,
              screen_source: str,
              ocr_parts: tuple[OcrOutput, dict[str, Any], preprocess.Rectified, list[OcrWord], list] | None,
              thresholds: Thresholds, engine_version: Callable[[], str], started: float,
              reread_version: str | None = None, *, screen_label: str | None = None) -> ImprovedResult:
    """
    品質不合格的結果（docs/02 第 5.3 節）：status=needs_review、alarm_code=null、readings=[]、warnings 給重拍建議。

    needs_recapture 而且已經讀過字時，保留全部文字欄位（raw_text、recognized_text、text_blocks、text_rereads…，
    讓覆核的人知道讀到了什麼），但不輸出警報碼和讀值；讀字前就被擋下時文字全空（_empty_data）。
    unrelated 一律不保留任何文字（docs/02 第 10 節：非設備畫面可能有敏感內容，不保存可辨識的內容）。
    model_version 照實際跑過的寫：讀字前被擋下沒有重辨識（reread-none），引擎那一段用 engine_version() 查。
    """
    data = _empty_data(evidence_id, sha256, report, screen_region, screen_source)
    details: dict[str, Any] = {"screen_source": screen_source, "quality_metrics": report.metrics.as_dict(), "withheld": []}
    if ocr_parts is None:
        version = engine_version()
    else:
        output, text_fields, rectified, parsed_words, parsed_quads = ocr_parts
        version = output.engine_version
        details["preprocess"] = rectified.params
        if report.status == "needs_recapture":
            details["word_boxes"] = word_boxes(parsed_words, parsed_quads)
            data.update(text_fields)
    lead = UNRELATED_WARNING if report.status == "unrelated" else NEEDS_RECAPTURE_WARNING
    return ImprovedResult(
        data=data,
        status="needs_review",
        confidence=None,
        model_version=build_model_version(version, thresholds, reread_version,
                                          screen_source=screen_label or screen_source),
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
