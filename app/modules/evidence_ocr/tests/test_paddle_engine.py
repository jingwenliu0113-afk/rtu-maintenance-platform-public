"""
PaddleOCR 短試（paddle_engine.py）：把 Paddle 的「一行一個框」整理成跟 Tesseract 一樣的 OcrWord、
出錯時退回 Tesseract、改良版可以不做點陣重讀（P-前處理 只比前置處理）。
不需要裝 Paddle：Paddle 本身換成假的。

    pytest app/modules/evidence_ocr/tests/test_paddle_engine.py -q
"""

import json

import numpy as np
import pytest

from app.modules.evidence_ocr import improved, ocr_engine, paddle_engine
from app.modules.evidence_ocr.ocr_engine import OcrOutput, OcrWord
from app.modules.evidence_ocr.paddle_engine import PaddleLine
from app.modules.evidence_ocr.parsing import parse_words
from app.modules.evidence_ocr.tests.m2_images import panel_photo


# ---------------------------------------------------------------------------
# 一、Paddle 的行 → OcrWord
# ---------------------------------------------------------------------------

def test_same_row_boxes_are_joined_left_to_right():
    """Paddle 常把「SAT」和「12.4 C」切成兩個框，而且順序可能先右後左；要依位置排回同一行、由左到右。"""
    lines = [PaddleLine("12.4 C", 0.96, [200, 100, 320, 130]),
             PaddleLine("SAT", 0.99, [50, 102, 120, 128]),
             PaddleLine("ALARM E07", 0.98, [50, 40, 300, 70])]
    words = paddle_engine.lines_to_words(lines)
    assert [w.text for w in words] == ["ALARM", "E07", "SAT", "12.4", "C"]
    # 同一行的字 line_id 一樣，不同行不一樣
    assert words[2].line_id == words[3].line_id == words[4].line_id
    assert words[0].line_id != words[2].line_id
    parsed = parse_words(words)
    assert parsed.alarm_code == "E07"
    assert [(r.name, r.value, r.unit) for r in parsed.readings] == [("SAT", 12.4, "C")]


def test_words_inherit_line_confidence_and_split_box():
    """一個框裡有好幾個字：每個字的信心＝那個框的信心；框依字元位置等比例切開，不超出原框。"""
    words = paddle_engine.lines_to_words([PaddleLine("SAT 12.4", 0.8, [0, 10, 80, 30])])
    assert [w.text for w in words] == ["SAT", "12.4"]
    assert all(w.confidence == 0.8 for w in words)
    sat, value = words
    assert sat.bbox[0] == 0 and value.bbox[2] == 80
    assert sat.bbox[2] <= value.bbox[0]
    assert sat.bbox[1] == value.bbox[1] == 10 and sat.bbox[3] == value.bbox[3] == 30


def test_empty_text_is_skipped():
    assert paddle_engine.lines_to_words([PaddleLine("  ", 0.9, [0, 0, 10, 10])]) == []


# ---------------------------------------------------------------------------
# 二、讀字函式：指定模型、只載入一次、灰階圖也能讀
# ---------------------------------------------------------------------------

class FakePaddle:
    """假的 PaddleOCR：記下建立時的設定，predict 回傳固定的一行。"""
    created = []

    def __init__(self, **settings):
        FakePaddle.created.append(settings)
        self.inputs = []

    def predict(self, image):
        self.inputs.append(image.shape)
        return [{"rec_texts": ["ALARM E07"], "rec_scores": [0.97], "rec_boxes": np.array([[5, 5, 90, 25]])}]


@pytest.fixture
def fake_paddle(monkeypatch):
    FakePaddle.created = []
    monkeypatch.setattr(paddle_engine, "_create_paddle", lambda **settings: FakePaddle(**settings))
    return FakePaddle


def test_reader_uses_pinned_models_and_loads_once(fake_paddle):
    reader = paddle_engine.PaddleReader()
    reader(np.zeros((40, 100, 3), np.uint8))
    reader(np.zeros((40, 100, 3), np.uint8))
    assert len(fake_paddle.created) == 1
    settings = fake_paddle.created[0]
    assert settings["text_detection_model_name"] == "PP-OCRv6_small_det"
    assert settings["text_recognition_model_name"] == "PP-OCRv6_small_rec"
    assert settings["device"] == "cpu"
    assert settings["enable_mkldnn"] is False


def test_reader_returns_ocr_output_and_accepts_gray(fake_paddle):
    """改良版轉正後是灰階圖；Paddle 要三個顏色通道，所以先轉成 BGR。"""
    reader = paddle_engine.PaddleReader()
    output = reader(np.zeros((40, 100), np.uint8))
    assert isinstance(output, OcrOutput)
    assert [w.text for w in output.words] == ["ALARM", "E07"]
    assert output.raw_text == "ALARM E07"
    assert output.engine_version.startswith("paddleocr-")
    assert reader.paddle.inputs == [(40, 100, 3)]


def test_reader_can_shrink_the_image_and_map_boxes_back(fake_paddle):
    """
    速度實驗（10/10）：轉正後的圖為了 Tesseract 放大到字高 40 像素，對 Paddle 太大、太慢。
    縮小比例 scale=0.5：交給 Paddle 的圖長寬都變一半；Paddle 回來的框（小圖座標）要放大回原圖座標，
    後面的點陣重讀、框映回原圖才會對。
    """
    reader = paddle_engine.PaddleReader(scale=0.5)
    output = reader(np.zeros((40, 100), np.uint8))
    assert reader.paddle.inputs == [(20, 50, 3)]
    boxes = [w.bbox for w in output.words]
    # 假 Paddle 回的框是小圖上的 [5, 5, 90, 25] → 原圖上的 [10, 10, 180, 50]
    assert min(b[0] for b in boxes) == 10 and max(b[2] for b in boxes) == 180
    assert all(b[1] == 10 and b[3] == 50 for b in boxes)
    assert "scale0.5" in output.engine_version


def test_reader_scale_must_be_between_0_and_1():
    with pytest.raises(ValueError):
        paddle_engine.PaddleReader(scale=1.5)
    with pytest.raises(ValueError):
        paddle_engine.PaddleReader(scale=0)


# ---------------------------------------------------------------------------
# 三、出錯時退回 Tesseract：改由改良版整張改走 Tesseract 管線（組長 10/14 第 1 點），
#     測試在 test_ocr_engine_choice.py（test_paddle_failure_*）
# ---------------------------------------------------------------------------

def test_default_reader_does_not_fall_back_by_itself(monkeypatch):
    """讀字器本身不退回 Tesseract：Paddle 出錯就把錯丟出去，讓改良版決定（才能連設定一起換回 Tesseract）。"""
    class BrokenPaddle(FakePaddle):
        def predict(self, image, **kwargs):
            raise RuntimeError("paddle crashed")

    monkeypatch.setattr(paddle_engine, "_create_paddle", lambda **settings: BrokenPaddle(**settings))
    monkeypatch.setattr(paddle_engine, "_READERS", {})
    with pytest.raises(RuntimeError, match="paddle crashed"):
        paddle_engine.default_reader()(np.zeros((40, 100), np.uint8))


# ---------------------------------------------------------------------------
# 四、改良版可以關掉點陣重讀（P-前處理 只換讀字引擎、只比前置處理）
# ---------------------------------------------------------------------------

def test_improved_can_skip_dot_matrix_reread(monkeypatch):
    called = []
    monkeypatch.setattr(improved, "reread_fields", lambda image, words: called.append(1) or (list(words), []))

    def ocr(image):
        return OcrOutput(words=[], raw_text="", engine_version="paddleocr-test")

    photo = panel_photo()[0]
    improved.run_improved(photo, evidence_id="e-1", sha256="abc", ocr=ocr, thresholds=improved.NO_THRESHOLDS,
                          reread=False)
    assert called == []
    improved.run_improved(photo, evidence_id="e-1", sha256="abc", ocr=ocr, thresholds=improved.NO_THRESHOLDS)
    assert called == [1]


# ---------------------------------------------------------------------------
# 五、字框改用 Paddle 的字位置（10/11 短試第三輪）
#     規則（先定好再跑）：每個字的範圍＝前一個空隙中點 → 下一個空隙中點；頭尾延伸到整行框的邊。
#     Paddle 給的字跟文字對不上時，退回字數等比例切。
# ---------------------------------------------------------------------------

def test_word_spans_cut_at_gap_midpoints():
    """'SAT 14.8 C'：Paddle 的字框很窄（只到字元出現的欄），範圍要延伸到空隙中點，不能直接用。"""
    line = PaddleLine("SAT 14.8 C", 0.9, [51, 196, 160, 235],
                      word_spans=[("SAT", 56, 84), ("14.8", 100, 133), ("C", 144, 150)])
    sat, value, unit = paddle_engine.lines_to_words([line])
    assert sat.bbox == [51, 196, 92, 235]          # 左邊到整行框的邊、右邊到 (84+100)/2
    assert value.bbox == [92, 196, 138, 235]       # (133+144)/2 = 138.5 → 138
    assert unit.bbox == [138, 196, 160, 235]       # 右邊到整行框的邊


def test_word_spans_mismatch_falls_back_to_proportional():
    """Paddle 的字跟文字對不上（例如字數不同）→ 用原本的字數等比例切，並計數。"""
    paddle_engine.SPLIT_STATS.clear()
    line = PaddleLine("SAT 12.4", 0.8, [0, 10, 80, 30], word_spans=[("SAT12.4", 0, 80)])
    words = paddle_engine.lines_to_words([line])
    assert [w.bbox for w in words] == [[0, 10, 30, 30], [40, 10, 80, 30]]
    assert paddle_engine.SPLIT_STATS["fallback"] == 1


def test_word_spans_from_paddle_output():
    """Paddle 的 text_word 會把空白也當一個字（' '、' %'）：去掉空白後才是真正的字。"""
    spans = paddle_engine.word_spans_from_paddle(
        ["OAD", " ", "48", " %"], [[203, 194, 226, 224], [232, 194, 237, 224], [237, 194, 254, 224], [254, 194, 271, 224]])
    assert spans == [("OAD", 203, 226), ("48", 237, 254), ("%", 254, 271)]


class FakeWordPaddle(FakePaddle):
    def predict(self, image, return_word_box=False):
        self.inputs.append((image.shape, return_word_box))
        result = {"rec_texts": ["ALARM E07"], "rec_scores": [0.97], "rec_boxes": np.array([[5, 5, 95, 25]])}
        if return_word_box:
            result["text_word"] = [["ALARM", " ", "E07"]]
            result["text_word_boxes"] = [np.array([[8, 5, 50, 25], [50, 5, 56, 25], [62, 5, 90, 25]])]
        return [result]


def test_reader_word_boxes_option(monkeypatch):
    monkeypatch.setattr(paddle_engine, "_create_paddle", lambda **settings: FakeWordPaddle(**settings))
    reader = paddle_engine.PaddleReader(word_boxes=True)
    output = reader(np.zeros((40, 100, 3), np.uint8))
    assert reader.paddle.inputs == [((40, 100, 3), True)]
    assert [w.bbox for w in output.words] == [[5, 5, 56, 25], [56, 5, 95, 25]]    # (50+62)/2 = 56
    assert "wordbox" in output.engine_version


# ---------------------------------------------------------------------------
# 六、Paddle 當主引擎時的 Tesseract 對照（組長 10/11 第 3、6 點：評估時另外跑同批照片）
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 七、第 6 點：P-完整 的門檻與 validation 對照（10/12）
# ---------------------------------------------------------------------------

def test_model_version_has_psm_only_for_tesseract():
    """版面模式（psm6）只有 Tesseract 有；主引擎是 Paddle 時 model_version 不能寫 psm6（照實際設定，組長 10/10 第 B 點）。"""
    paddle = improved.build_model_version("paddleocr-3.7.0+PP-OCRv5_mobile_det", improved.NO_THRESHOLDS)
    tesseract = improved.build_model_version("tesseract-5.5.3", improved.NO_THRESHOLDS)
    assert "psm6" not in paddle
    assert "psm6" in tesseract
    assert "psm6" in improved.build_model_version("(engine)", improved.NO_THRESHOLDS)   # calibrate 記管線用，維持原樣


# ---------- 實驗分支 m2-lab：Paddle 讀值名稱、單位的形近字修正（fieldfix-v1） ----------

def _words(*texts):
    return [OcrWord(text=t, confidence=0.9, bbox=[i * 10, 0, i * 10 + 8, 10], line_id=(0, 0, 0)) for i, t in enumerate(texts)]


def test_field_fix_repairs_lookalike_label_and_unit():
    fixed, _ = paddle_engine.fix_field_words(_words("SAT", "12.4", "C", "0ad", "35", "x"))
    assert [w.text for w in fixed] == ["SAT", "12.4", "C", "OAD", "35", "%"]
    assert [w.text for w in paddle_engine.fix_field_words(_words("08D", "5", "x"))[0]] == ["OAD", "5", "%"]


def test_field_fix_leaves_other_words_alone():
    words = _words("UNIT", "RTU-20", "ALARM", "E07", "x", "0", "STATUS")
    fixed, log = paddle_engine.fix_field_words(words)
    assert [w.text for w in fixed] == [w.text for w in words] and log == []
    # 名稱後面不是數字就不改（例如「OAD」單獨一行被讀成 0AD 也不動）
    assert [w.text for w in paddle_engine.fix_field_words(_words("0AD", "x"))[0]] == ["0AD", "x"]


# ---------- 組長 10/14 第 2 點：讀字器回的是 Paddle 原文，形近字修正另外做、另外記 ----------

def test_reader_does_not_fix_lookalike_words(monkeypatch):
    """PaddleReader 的 raw_text 和字都是 Paddle 原文（「0ad 35 x」不改）；版本不寫 fieldfix（修正在改良版做）。"""
    class LookalikePaddle(FakePaddle):
        def predict(self, image):
            return [{"rec_texts": ["0ad 35 x"], "rec_scores": [0.9], "rec_boxes": np.array([[5, 5, 90, 25]])}]

    monkeypatch.setattr(paddle_engine, "_create_paddle", lambda **settings: LookalikePaddle(**settings))
    output = paddle_engine.PaddleReader()(np.zeros((40, 100), np.uint8))
    assert output.raw_text == "0ad 35 x"
    assert [w.text for w in output.words] == ["0ad", "35", "x"]
    assert paddle_engine.FIELD_FIX_VERSION not in output.engine_version


def test_field_fix_log_records_original_and_fixed_words():
    words = _words("SAT", "12.4", "C", "0ad", "35", "x")
    fixed, log = paddle_engine.fix_field_words(words)
    assert [w.text for w in words] == ["SAT", "12.4", "C", "0ad", "35", "x"]       # 傳進來的字不改
    assert [(item["field"], item["index"], item["engine_text"], item["candidate_text"]) for item in log] == [
        ("OAD.name", 3, "0ad", "OAD"), ("OAD.unit", 5, "x", "%")]
    assert all(item["method"] == paddle_engine.FIELD_FIX_VERSION and item["adopted"] for item in log)
    assert log[0]["confidence"] == log[0]["engine_confidence"] == 0.9
    assert log[0]["bbox"] == words[3].bbox
