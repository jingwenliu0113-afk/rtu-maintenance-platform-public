"""
讀字引擎設定 RTU_OCR_ENGINE（improved.ocr_engine_choice）：沒設照舊 Tesseract；設 paddle 改用 Paddle 和它的設定
（不重認、模糊門檻 0.30、Paddle 門檻檔、找不到螢幕時用字推螢幕框）。Paddle 用假的，不需要裝。

    pytest app/modules/evidence_ocr/tests/test_ocr_engine_choice.py -q
"""

import numpy as np
import pytest

from app.modules.evidence_ocr import improved, paddle_engine, quality, screen
from app.modules.evidence_ocr.ocr_engine import OcrOutput, OcrWord
from app.modules.evidence_ocr.tests.m2_images import panel_photo
from app.modules.evidence_ocr.tests.test_improved import fake_ocr

PADDLE_ENGINE = "paddleocr-3.7.0+PP-OCRv6_small_det+PP-OCRv6_small_rec+scale0.45+wordbox+fieldfix-v1"


@pytest.fixture
def paddle_mode(monkeypatch):
    """RTU_OCR_ENGINE=paddle，Paddle 讀字器換成假的（回傳同一組字，引擎版本寫 Paddle）。記錄呼叫次數。"""
    monkeypatch.setenv(improved.OCR_ENGINE_ENV, "paddle")
    reader = fake_ocr(engine=PADDLE_ENGINE)
    monkeypatch.setattr(paddle_engine, "default_reader", lambda: reader)
    monkeypatch.setattr(paddle_engine, "configured_version", lambda: PADDLE_ENGINE)
    return reader


def run(photo=None, **kwargs):
    photo = panel_photo()[0] if photo is None else photo
    return improved.run_improved(photo, evidence_id="e-1", sha256="abc", **kwargs)


def test_engine_defaults_to_tesseract(monkeypatch):
    monkeypatch.delenv(improved.OCR_ENGINE_ENV, raising=False)
    assert improved.ocr_engine_choice() == "tesseract"
    monkeypatch.setenv(improved.OCR_ENGINE_ENV, "something-else")
    assert improved.ocr_engine_choice() == "tesseract"
    monkeypatch.setenv(improved.OCR_ENGINE_ENV, " Paddle ")
    assert improved.ocr_engine_choice() == "paddle"


def test_tesseract_mode_is_unchanged(monkeypatch):
    """沒設引擎：用 Tesseract（這裡換成假的）、照樣做點陣重認、品質版本是 quality-v5、門檻是 improved_thresholds.json。"""
    monkeypatch.delenv(improved.OCR_ENGINE_ENV, raising=False)
    tesseract = fake_ocr()
    monkeypatch.setattr(improved, "_default_ocr", tesseract)
    calls = []
    monkeypatch.setattr(improved, "reread_fields", lambda image, words: calls.append(1) or (list(words), []))
    result = run()
    assert tesseract.calls and calls
    assert f"+{quality.QUALITY_VERSION}+" in result.model_version and "psm6" in result.model_version
    assert result.model_version.endswith("+" + improved.load_thresholds().version)


def test_paddle_mode_uses_paddle_settings(paddle_mode, monkeypatch):
    """設 paddle：用 Paddle 讀字器、不做點陣重認、品質版本 quality-v5p、沒有 psm、門檻用 Paddle 門檻檔。"""
    calls = []
    monkeypatch.setattr(improved, "reread_fields", lambda image, words: calls.append(1) or (list(words), []))
    result = run()
    assert paddle_mode.calls and not calls
    assert f"+{improved.PADDLE_QUALITY_VERSION}+" in result.model_version
    assert "psm6" not in result.model_version and "+reread-none+" in result.model_version
    assert result.model_version.endswith("+" + improved.load_thresholds(improved.PADDLE_THRESHOLDS_FILE).version)
    assert result.data["alarm_code"] == "E07"


def test_paddle_thresholds_file_matches_the_paddle_pipeline():
    """Paddle 門檻檔記的管線＝程式現在組出來的 Paddle 管線（改了 Paddle 模式的任何一段卻沒重選，這裡會失敗）。"""
    thresholds = improved.load_thresholds(improved.PADDLE_THRESHOLDS_FILE)
    assert thresholds.version == "thr-e9b-1"
    assert thresholds.source["pipeline"] == improved.build_model_version(
        "paddleocr-(engine)", improved.NO_THRESHOLDS, None).rsplit("+", 1)[0]


def test_blur_hard_floor_depends_on_engine():
    """銳利度 0.35：Tesseract（門檻 0.40）讀字前就擋；Paddle（0.30）先讀字，落在「可能模糊」。"""
    metrics = quality.QualityMetrics(whole_std=50.0, whole_sharpness=0.9, screen_found=True, screen_sharpness=0.35,
                                     screen_contrast=100.0, screen_mean=80.0)
    assert quality.precheck(metrics).issues == ["blur"]
    assert quality.precheck(metrics, quality.PADDLE_SCREEN_BLUR_HARD_MIN_SHARPNESS) is None
    assert quality.maybe_blurred(metrics, quality.PADDLE_SCREEN_BLUR_HARD_MIN_SHARPNESS)
    assert not quality.maybe_blurred(metrics)


def words_at(texts_and_boxes):
    return [OcrWord(text=text, confidence=0.9, bbox=box, line_id=(0, 0, i)) for i, (text, box) in enumerate(texts_and_boxes)]


def test_text_screen_from_equipment_words():
    """整張照片讀到 3 種以上設備關鍵字 → 字框外擴成螢幕框（在照片內、包住所有字）；不到 3 種 → None。"""
    photo = np.zeros((900, 1200, 3), np.uint8)
    words = words_at([("ALARM", [400, 300, 520, 330]), ("E07", [540, 300, 600, 330]), ("SAT", [400, 360, 460, 390]),
                      ("12.4", [480, 360, 560, 390]), ("RAT", [400, 420, 460, 450]), ("22.0", [480, 420, 560, 450])])
    quad = improved.find_screen_by_text(photo, read=lambda pixels: OcrOutput(words, "", PADDLE_ENGINE))
    assert quad is not None
    assert quad[:, 0].min() < 400 and quad[:, 0].max() > 600 and quad[:, 1].min() < 300 and quad[:, 1].max() > 450
    assert (quad >= 0).all() and (quad[:, 0] <= 1200).all() and (quad[:, 1] <= 900).all()
    sign = words_at([("MEETING", [400, 300, 600, 340]), ("ROOM", [620, 300, 720, 340])])
    assert improved.find_screen_by_text(photo, read=lambda pixels: OcrOutput(sign, "", PADDLE_ENGINE)) is None


def test_text_screen_failure_keeps_the_original_result():
    """備援讀字出錯（例如 Paddle 壞了）→ 回 None，不影響原本的結果。"""
    def broken(pixels):
        raise RuntimeError("paddle broken")
    assert improved.find_screen_by_text(np.zeros((100, 100, 3), np.uint8), read=broken) is None


def test_paddle_mode_falls_back_to_text_screen_when_screen_not_found(paddle_mode, monkeypatch):
    """Paddle 模式、自動找不到螢幕 → 用字推出的螢幕框再辨識；screen_source 照樣是 auto，model_version 標 screen-text-v1。"""
    photo, corners = panel_photo()
    monkeypatch.setattr(screen, "find_screen", lambda pixels: screen.ScreenResult(quad=None, text_marks=0,
                                                                                  char_height=0.0, candidates=0))
    monkeypatch.setattr(improved, "find_screen_by_text", lambda pixels: np.float32(corners))
    result = run(photo)
    assert result.data["quality_status"] == "readable" and result.data["screen_source"] == "auto"
    assert f"+{improved.TEXT_SCREEN_VERSION}+" in result.model_version


def test_text_screen_not_used_in_tesseract_mode(monkeypatch):
    monkeypatch.delenv(improved.OCR_ENGINE_ENV, raising=False)
    monkeypatch.setattr(improved, "_default_ocr", fake_ocr())
    monkeypatch.setattr(screen, "find_screen", lambda pixels: screen.ScreenResult(quad=None, text_marks=0,
                                                                                  char_height=0.0, candidates=0))
    called = []
    monkeypatch.setattr(improved, "find_screen_by_text", lambda pixels: called.append(1))
    result = run(panel_photo()[0])
    assert result.data["quality_status"] == "needs_recapture" and not called


def test_text_screen_is_tried_only_once(paddle_mode, monkeypatch):
    """推出來的螢幕框還是失敗 → 不會再推一次（不會無限重試）。"""
    monkeypatch.setattr(screen, "find_screen", lambda pixels: screen.ScreenResult(quad=None, text_marks=0,
                                                                                  char_height=0.0, candidates=0))
    calls = []
    # 推出來的框落在照片左上角沒有字的背景（面板在中間）→ 第二次照樣失敗
    monkeypatch.setattr(improved, "find_screen_by_text",
                        lambda pixels: calls.append(1) or np.float32([[10, 10], [250, 10], [250, 150], [10, 150]]))
    result = run(panel_photo()[0])
    assert len(calls) == 1 and result.data["quality_status"] != "readable"


def test_blank_photo_does_not_try_text_screen(paddle_mode, monkeypatch):
    """空白（整張幾乎同一色）在讀字前就判 blank，不是「找螢幕失敗」，不走備援。"""
    called = []
    monkeypatch.setattr(improved, "find_screen_by_text", lambda pixels: called.append(1))
    result = run(np.zeros((960, 1280, 3), np.uint8))
    assert result.data["quality_issues"] == ["blank"] and not called
