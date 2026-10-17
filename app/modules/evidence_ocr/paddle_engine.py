"""
M2 讀字引擎：PaddleOCR（選用）。回傳跟 Tesseract 一樣的 OcrOutput，可以跟 ocr_engine.run_tesseract 互換。

怎麼啟用：預設就是（組長 2026-10-17 定案）；improved.py 讀環境變數 RTU_OCR_ENGINE，沒設或設 paddle 都用 Paddle，
明確設 tesseract 才改用 Tesseract（沒裝 Paddle 的電腦）。Paddle 沒裝或出錯時，照片整張改走 Tesseract（+fallback）。
Paddle 不在專案的 requirements.txt 裡，要另外裝在獨立環境（paddlepaddle 3.4.0、paddleocr 3.7.0）；
paddleocr 要到真的讀字時才 import，沒裝 Paddle 的環境照樣能跑測試。

在整體流程中的位置：

    improved.run_improved（預設 Paddle）→ 轉正後的螢幕 → 【這個檔案：default_reader()】
    找不到螢幕時的備援 → 整張照片 → 【這個檔案：whole_photo_reader()】（improved.py 用讀到的字推螢幕框）

為什麼要整理成 OcrWord：
  Paddle 回傳的是「一個框一段文字」（例如 "UNIT RTU-11"），而且同一行常被切成好幾個框（"SAT"、"12.4 C"），
  順序也不一定由左到右。後面的 parsing.py 是把字依序接成一串再用正規表示式找「SAT 12.4 C」，
  所以這裡要：① 把高度重疊的框排成同一行、由左到右；② 每個框依空白拆成字（用 Paddle 給的字位置切）。

設定的來歷（只用 development＋補拍照片定，validation 比較見 REPORT 第 11 節）：
  - 模型：PP-OCRv6_small 找字＋認字。官方 PP-OCRv6（2026-06）明寫強化數碼顯示屏、點陣字元；
    development＋補拍 86 組比較 v5 mobile、v5 微調、v6 tiny／small／medium，v6 small 讀對最多、沒有讀錯、速度第二快。
  - 讀字前縮成 0.45 倍：改良版轉正後為了 Tesseract 把字放大到 40 像素高，對 Paddle 太大太慢；0.6／0.45／0.35 比較，0.45 最好。
  - 讀值名稱、單位的形近字修正（fieldfix-v1，見 fix_field_words）：由改良版在讀字之後做，
    PaddleReader 回的 raw_text 和字一律是 Paddle 原文（組長 10/14 第 2 點）。
  - Paddle 出錯時由改良版（improved.run_improved）整張照片改走 Tesseract 的完整管線（組長 10/14 第 1 點），
    這個檔案不自己退回。
"""

import os
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any, Callable

import cv2
import numpy as np

from app.modules.evidence_ocr.ocr_engine import OcrOutput, OcrWord

# 指定模型（不靠預設：paddleocr 3.7 只給語言 en 時可能選到較大的 PP-OCRv6 medium）
DETECTION_MODEL = "PP-OCRv6_small_det"
RECOGNITION_MODEL = "PP-OCRv6_small_rec"
# 讀字前縮小的比例：改良版正常辨識用 READ_SCALE；找不到螢幕時讀整張照片用 WHOLE_PHOTO_SCALE（0.35 太小，推出的螢幕框不準）
READ_SCALE = 0.45
WHOLE_PHOTO_SCALE = 0.5
# 建立 PaddleOCR 的完整設定，會寫進紀錄
PADDLE_SETTINGS: dict[str, Any] = {
    "text_detection_model_name": DETECTION_MODEL,
    "text_recognition_model_name": RECOGNITION_MODEL,
    # 照片已經依 EXIF 轉正、改良版也會自己轉正，所以不用 Paddle 的整頁轉向、去彎曲、文字行轉向
    "use_doc_orientation_classify": False,
    "use_doc_unwarping": False,
    "use_textline_orientation": False,
    "device": "cpu",
    # Paddle 3.4 在 Windows CPU 上開 oneDNN 加速會丟 NotImplementedError（onednn_instruction.cc），所以關掉
    "enable_mkldnn": False,
}
# 模型存放位置：有設這個環境變數就用它（短試用 F:\paddle-models），沒設就用 Paddle 的預設位置
MODEL_DIR_ENV = "RTU_PADDLE_MODEL_DIR"
# 換成自己微調的辨識模型（實驗分支 m2-lab 的 lab/paddle_finetune）（匯出後的推論模型資料夾）。沒設就用上面的官方 RECOGNITION_MODEL（PP-OCRv6_small_rec）
REC_MODEL_DIR_ENV = "RTU_PADDLE_REC_MODEL_DIR"


# 每個框用哪種方式切字的次數（評估時印出來：用 Paddle 字位置幾次、對不上退回等比例幾次）
SPLIT_STATS: Counter = Counter()


@dataclass
class PaddleLine:
    """
    Paddle 讀出的一個框：文字、信心（0～1）、外框 [x0, y0, x1, y1]。
    word_spans：Paddle 給的每個字的左右位置 [(字, 左, 右), ...]（return_word_box，10/11 第三輪）；沒有就是 None。
    """
    text: str
    confidence: float
    box: list[int]
    word_spans: list[tuple[str, int, int]] | None = None


def _create_paddle(**settings: Any) -> Any:
    """建立 PaddleOCR（第一次會下載模型）。獨立成函式，測試可以換成假的。"""
    model_dir = os.environ.get(MODEL_DIR_ENV)
    if model_dir:
        os.environ.setdefault("PADDLE_PDX_CACHE_HOME", model_dir)
    from paddleocr import PaddleOCR
    return PaddleOCR(**settings)


def paddle_version() -> str:
    """
    paddleocr 的版本。沒裝、或裝壞了（import 或讀版本時丟任何錯，例如依賴錯誤）都回 paddleocr-unknown，不往外丟：
    啟動暖機、照片退回 Tesseract 時都會用到這裡，這裡出錯會讓網站起不來、退回也跟著失敗（組長 #104 複查）。
    """
    try:
        import paddleocr
        return f"paddleocr-{paddleocr.__version__}"
    except Exception:
        return "paddleocr-unknown"


class PaddleReader:
    """
    讀字函式（跟 run_tesseract 一樣：給圖、回 OcrOutput）。
    PaddleOCR 只在第一次呼叫時建立一次，之後重複使用（模型先載入好；第一次載入的時間由評估的暖機那一張吸收）。

    同一個讀字器一次只讓一張圖讀（self._lock）：網站同時收到好幾張照片時，FastAPI 會用好幾個執行緒同時呼叫這裡，
    但同一份 PaddleOCR 不能同時讀兩張圖。10/16 在 Windows 實測 4 個執行緒同時讀 40 次：2 次丟 IndexError、
    11 次讀出的字跟單獨讀時不一樣（不會報錯，等於悄悄讀錯）。加鎖後排隊讀，40 次全部跟單獨讀一樣。
    鎖也包住第一次建立 PaddleOCR，兩張照片同時進來時不會各建一份。
    """

    def __init__(self, scale: float = 1.0, word_boxes: bool = False) -> None:
        """
        scale：交給 Paddle 之前把圖縮小的比例（0～1，1 是不縮）。
        為什麼要縮：改良版轉正後的圖為了 Tesseract 把字放大到 40 像素高，圖很大；Paddle 偵測文字的時間跟像素數有關，
        開發組 P-前處理 只讀螢幕，p50 3.7 秒反而比讀整張原圖的 3.2 秒慢（10/10 速度實驗）。
        word_boxes：要 Paddle 一起回傳每個字的位置（return_word_box），切字時用它找字和字之間的空隙（見 _split_line）。
        """
        if not 0 < scale <= 1:
            raise ValueError("scale 要在 0～1 之間（1 是不縮小）")
        self.scale = scale
        self.word_boxes = word_boxes
        self.paddle: Any = None
        self.version = ""
        self._lock = threading.Lock()

    def __call__(self, pixels: np.ndarray) -> OcrOutput:
        """讀一張圖；同一個讀字器同時只讀一張，其他的排隊（原因見類別說明）。"""
        with self._lock:
            return self._read(pixels)

    def _read(self, pixels: np.ndarray) -> OcrOutput:
        """真正讀字：第一次先建立 PaddleOCR，再縮圖、交給 Paddle、整理成 OcrWord。"""
        if self.paddle is None:
            settings = dict(PADDLE_SETTINGS)
            rec_dir = os.environ.get(REC_MODEL_DIR_ENV)
            if rec_dir:
                settings["text_recognition_model_dir"] = rec_dir
            self.paddle = _create_paddle(**settings)
            self.version = f"{paddle_version()}+{DETECTION_MODEL}+{RECOGNITION_MODEL}"
            if rec_dir:
                self.version += f"+rec:{os.path.basename(os.path.normpath(rec_dir))}"   # 微調過的模型，版本要分得出來
            if self.scale != 1:
                self.version += f"+scale{self.scale:g}"     # 縮小比例也是設定，寫進版本才能追溯
            if self.word_boxes:
                self.version += "+wordbox"
        bgr = cv2.cvtColor(pixels, cv2.COLOR_GRAY2BGR) if pixels.ndim == 2 else pixels
        if self.scale != 1:
            height, width = bgr.shape[:2]
            size = (max(1, round(width * self.scale)), max(1, round(height * self.scale)))
            # INTER_AREA：縮小時用面積平均，不會產生鋸齒（跟 preprocess 縮小時一樣）
            bgr = cv2.resize(bgr, size, interpolation=cv2.INTER_AREA)
        result = (self.paddle.predict(bgr, return_word_box=True) if self.word_boxes else self.paddle.predict(bgr))[0]
        # Paddle 回來的框是縮小後的座標，除以 scale 放大回原圖（轉正後的圖）座標，後面的點陣重讀、映回原圖才對得上
        lines = [PaddleLine(str(text), float(score), [round(int(v) / self.scale) for v in box])
                 for text, score, box in zip(result["rec_texts"], result["rec_scores"], result["rec_boxes"])]
        if self.word_boxes:
            for line, texts, boxes in zip(lines, result["text_word"], result["text_word_boxes"]):
                line.word_spans = [(text, round(x0 / self.scale), round(x1 / self.scale))
                                   for text, x0, x1 in word_spans_from_paddle(texts, boxes)]
        words = lines_to_words(lines)
        # 原文照 Paddle 讀到的，不做形近字修正（修正由改良版做、另外記，raw_text 才是真正的 OCR 原文）
        return OcrOutput(words=words, raw_text=_join_rows(words), engine_version=self.version)


# Paddle 常把讀值的名稱、單位讀成形狀很像的字，解析規則（parsing.py，跟 Tesseract 共用）
# 就認不出那一欄。只在 Paddle 的輸出裡、而且只在「名稱 數字 單位」這個位置改回來，不動共用的解析規則。
# development：PHONE-001「0ad 35 x」、PHONE-006「OAD 5 x」、PHONE-010「08D 5 x」（點陣重認關掉後 OAD 都因此沒輸出）。
# 改過的字由改良版記進 data.text_rereads（method 寫這個版本），raw_text 保留原字。
FIELD_FIX_VERSION = "fieldfix-v1"
_LABEL_LOOKALIKE = str.maketrans({"0": "O", "8": "A", "5": "S", "Q": "O"})
_UNIT_LOOKALIKE = {"x": "%", "X": "%", "×": "%", "c": "C", "€": "C"}
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?$")


def fix_field_words(words: list[OcrWord]) -> tuple[list[OcrWord], list[dict[str, Any]]]:
    """
    「名稱 數字 單位」三個字連在一起時：名稱換掉形狀像的字（0→O、8→A、5→S、Q→O，大小寫不管）後是 SAT／RAT／OAD 就改成它；
    緊接在數字後面的單位是 x、×（→ %）或 c、€（→ C）就改掉。其他字一律不動（不會把一般的 0 改成 O）。

    回傳 (改過的字清單, 每個改過的字一筆紀錄)。words 本身不會被改。紀錄跟 improved.reread_fields 同一種格式，
    改良版會轉成 data.text_rereads：
        field             "OAD.name"（名稱）或 "OAD.unit"（單位）
        index             第幾個字（words 的索引）
        engine_text、engine_confidence   Paddle 原本讀到的字和信心
        candidate_text    修正後的字
        confidence        修正後用的信心（形近字修正不另外算信心，沿用 Paddle 的）
        bbox              這個字的框
        adopted           一定是 True（有改才記）
        method            FIELD_FIX_VERSION
    """
    fixed = list(words)
    log: list[dict[str, Any]] = []

    def change(index: int, field_name: str, text: str) -> None:
        """第 index 個字換成 text（位置、信心不變），記一筆紀錄。"""
        word = fixed[index]
        if word.text == text:
            return
        fixed[index] = replace(word, text=text)
        log.append({"field": field_name, "index": index, "engine_text": word.text,
                    "engine_confidence": word.confidence, "candidate_text": text, "confidence": word.confidence,
                    "bbox": list(word.bbox), "adopted": True, "method": FIELD_FIX_VERSION})

    for i in range(len(fixed) - 1):
        label = fixed[i].text.upper().translate(_LABEL_LOOKALIKE)
        if label not in ("SAT", "RAT", "OAD") or not _NUMBER.match(fixed[i + 1].text):
            continue
        change(i, f"{label}.name", label)
        if i + 2 < len(fixed) and fixed[i + 2].text in _UNIT_LOOKALIKE:
            change(i + 2, f"{label}.unit", _UNIT_LOOKALIKE[fixed[i + 2].text])
    return fixed, log


def lines_to_words(lines: list[PaddleLine]) -> list[OcrWord]:
    """
    把 Paddle 的框排成行、拆成字。

    排行的規則：框依上緣排序，一個框跟目前這一行的垂直範圍重疊超過「兩者中較矮那個高度的一半」，就算同一行；
    每一行裡依左緣由左到右。行號放在 line_id 的第三格（前兩格固定 0，對應 Tesseract 的區塊、段落）。
    """
    rows: list[list[PaddleLine]] = []
    row_ranges: list[list[int]] = []        # 每一行目前的 [上緣, 下緣]
    for line in sorted((l for l in lines if l.text.strip()), key=lambda l: (l.box[1], l.box[0])):
        top, bottom = line.box[1], line.box[3]
        for row, span in zip(rows, row_ranges):
            overlap = min(bottom, span[1]) - max(top, span[0])
            if overlap > 0.5 * min(bottom - top, span[1] - span[0]):
                row.append(line)
                span[0], span[1] = min(top, span[0]), max(bottom, span[1])
                break
        else:
            rows.append([line])
            row_ranges.append([top, bottom])

    words: list[OcrWord] = []
    for row_number, row in enumerate(rows):
        for line in sorted(row, key=lambda l: l.box[0]):
            words.extend(_split_line(line, (0, 0, row_number)))
    return words


def word_spans_from_paddle(texts: list[str], boxes: Any) -> list[tuple[str, int, int]]:
    """
    Paddle 的 text_word／text_word_boxes → [(字, 左, 右), ...]。
    Paddle 把空白也當成一個「字」（' '），有時空白會黏在字前面（' %'），所以去掉空白、丟掉空的。
    """
    spans = []
    for text, box in zip(texts, boxes):
        text = str(text).strip()
        if text:
            spans.append((text, int(box[0]), int(box[2])))
    return spans


def _split_line(line: PaddleLine, line_id: tuple[int, int, int]) -> list[OcrWord]:
    """
    一個框依空白拆成字，信心沿用整個框的信心。每個字的左右範圍：

    - 有 Paddle 的字位置、而且字跟文字一一對得上：從「前一個空隙的中點」到「下一個空隙的中點」，頭尾延伸到整行框的邊。
      不直接用 Paddle 的字框：它是辨識時字元出現的那幾欄，比字窄很多（例如 C 只有 6 像素寬），點陣重讀會切掉半個字；
      但字和字之間的空隙位置是準的（10/11 短試第三輪；字數等比例切會把 % 切歪，PHONE-007、013 的 % 被認成 C）。
    - 否則照字元位置等比例切（原本的做法），SPLIT_STATS 記一次。
    """
    text = line.text
    x0, y0, x1, y1 = line.box
    pieces = text.split()
    if line.word_spans is not None:
        if [span[0] for span in line.word_spans] == pieces:
            SPLIT_STATS["wordbox"] += 1
            cuts = [int((left[2] + right[1]) / 2) for left, right in zip(line.word_spans, line.word_spans[1:])]
            edges = [x0, *cuts, x1]
            return [OcrWord(text=piece, confidence=round(line.confidence, 4), bbox=[edges[i], y0, edges[i + 1], y1],
                            line_id=line_id) for i, piece in enumerate(pieces)]
        SPLIT_STATS["fallback"] += 1
    width_per_char = (x1 - x0) / max(len(text), 1)
    words = []
    position = 0
    for piece in text.split():
        start = text.index(piece, position)
        end = start + len(piece)
        position = end
        words.append(OcrWord(text=piece, confidence=round(line.confidence, 4),
                             bbox=[round(x0 + start * width_per_char), y0, round(x0 + end * width_per_char), y1],
                             line_id=line_id))
    return words


def _join_rows(words: list[OcrWord]) -> str:
    rows: dict[tuple[int, int, int], list[str]] = {}
    for word in words:
        rows.setdefault(word.line_id, []).append(word.text)
    return "\n".join(" ".join(row) for row in rows.values())


# ---------- 改良版用的共用讀字器（模型只載入一次） ----------

_READERS: dict[str, Callable[[np.ndarray], OcrOutput]] = {}


def default_reader() -> Callable[[np.ndarray], OcrOutput]:
    """改良版正常辨識用：0.45 倍、用字位置切字。出錯會丟出原本的例外，由改良版整張改走 Tesseract 管線。"""
    if "default" not in _READERS:
        _READERS["default"] = PaddleReader(scale=READ_SCALE, word_boxes=True)
    return _READERS["default"]


def whole_photo_reader() -> Callable[[np.ndarray], OcrOutput]:
    """找不到螢幕時的備援：整張照片 0.5 倍給 Paddle 讀（不退回 Tesseract：Tesseract 讀整張照片幾乎讀不到字）。"""
    if "whole" not in _READERS:
        _READERS["whole"] = PaddleReader(scale=WHOLE_PHOTO_SCALE, word_boxes=True)
    return _READERS["whole"]


def configured_version() -> str:
    """
    改良版 Paddle 模式的引擎那一段版本：PaddleReader 的版本再加上形近字修正（fieldfix-v1）。
    還沒讀字（照片在讀字前就被擋下）時 model_version 也寫這個。
    """
    version = f"{paddle_version()}+{DETECTION_MODEL}+{RECOGNITION_MODEL}"
    rec_dir = os.environ.get(REC_MODEL_DIR_ENV)
    if rec_dir:
        version += f"+rec:{os.path.basename(os.path.normpath(rec_dir))}"
    return f"{version}+scale{READ_SCALE:g}+wordbox+{FIELD_FIX_VERSION}"


# ---------- 伺服器啟動暖機（組長 10/16） ----------
# 兩個讀字器（正常辨識、找不到螢幕時讀整張照片）各自有一份 PaddleOCR，第一次讀字才載入模型：
# 10/15 Mac 實測第一張真照片 37.6 秒、第一次用字推螢幕框 4.5 秒。伺服器啟動時先各讀一次，使用者的第一張照片就不用等。
# 不能用空白圖、也不能走完整辨識流程：品質檢查會先擋下，根本沒跑到 Paddle（10/15 踩過）。

_WARMUP: dict[str, Any] | None = None


def _warmup_image() -> np.ndarray:
    """暖機用的圖：白底黑字三行（跟 RTU 螢幕一樣的內容），讓找字、認字兩個模型都真的跑一次。"""
    canvas = np.full((260, 900, 3), 255, np.uint8)
    for row, text in enumerate(("UNIT RTU-02", "SAT 12.4 C", "ALARM E07")):
        cv2.putText(canvas, text, (30, 70 + row * 75), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 3, cv2.LINE_AA)
    return canvas


def warm_up() -> dict[str, Any]:
    """
    兩個讀字器各讀暖機圖兩次：第一次是冷啟動（含載入模型），第二次是暖機後；秒數分開記。
    回傳（也存起來給健康檢查看）：
        status   ok：兩個都讀到字／no_text：有一個什麼字都沒讀到（不算暖機成功）／failed：Paddle 出錯（error 寫原因）
        readers  {"default": {...}, "whole": {...}}，各自 cold_seconds、warm_seconds、words（第二次讀到幾個字）
    出錯不往外丟：伺服器照樣啟動，之後的照片由改良版照原本規則退回 Tesseract。
    """
    global _WARMUP
    readers: dict[str, dict[str, Any]] = {}
    status: dict[str, Any] = {"status": "ok", "engine_version": None, "readers": readers}
    try:   # 版本偵測、暖機圖、建立讀字器、讀字，任何一步出錯都記 failed（組長 #104 複查：原本版本偵測在 try 外）
        status["engine_version"] = configured_version()
        image = _warmup_image()
        for name, get_reader in (("default", default_reader), ("whole", whole_photo_reader)):
            reader = get_reader()
            started = time.perf_counter()
            reader(image)
            cold = time.perf_counter() - started
            started = time.perf_counter()
            output = reader(image)
            warm = time.perf_counter() - started
            readers[name] = {"cold_seconds": round(cold, 3), "warm_seconds": round(warm, 3),
                             "words": len(output.words)}
            if not output.words:
                status["status"] = "no_text"
    except Exception as failure:  # 沒裝 Paddle、版本偵測失敗、模型檔壞了、記憶體不夠……
        status.update(status="failed", error=f"{type(failure).__name__}: {failure}")
    _WARMUP = status
    return status


def warmup_status() -> dict[str, Any] | None:
    """最近一次暖機的結果（還沒暖機是 None）。"""
    return _WARMUP
