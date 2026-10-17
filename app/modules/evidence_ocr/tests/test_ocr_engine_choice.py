"""
讀字引擎設定 RTU_OCR_ENGINE（improved.ocr_engine_choice）：組長 2026-10-17 定案預設 Paddle（acceptance-v002-run1 五條切換成立），
沒設就用 Paddle 和它的設定（不重認、模糊門檻 0.30、Paddle 門檻檔、找不到螢幕時用字推螢幕框）；明確設 tesseract 才用 Tesseract
（故障備援、沒裝 Paddle 的電腦）。Paddle 用假的，不需要裝。

    pytest app/modules/evidence_ocr/tests/test_ocr_engine_choice.py -q
"""

import shutil
from pathlib import Path

import numpy as np
import pytest

from app.modules.evidence_ocr import improved, paddle_engine, quality, screen
from app.modules.evidence_ocr.image_files import decode_image
from app.modules.evidence_ocr.ocr_engine import OcrOutput, OcrWord
from app.modules.evidence_ocr.tests.m2_images import panel_photo
from app.modules.evidence_ocr.tests.test_improved import fake_ocr

PADDLE_ENGINE = "paddleocr-3.7.0+PP-OCRv6_small_det+PP-OCRv6_small_rec+scale0.45+wordbox+fieldfix-v1"
# Paddle 讀字器本身回的版本（沒有形近字修正；修正在改良版做，版本由改良版補上 +fieldfix-v1）
PADDLE_READER = PADDLE_ENGINE.removesuffix("+fieldfix-v1")


@pytest.fixture
def paddle_mode(monkeypatch):
    """RTU_OCR_ENGINE=paddle，Paddle 讀字器換成假的（回傳同一組字，引擎版本寫 Paddle）。記錄呼叫次數。"""
    monkeypatch.setenv(improved.OCR_ENGINE_ENV, "paddle")
    reader = fake_ocr(engine=PADDLE_READER)
    monkeypatch.setattr(paddle_engine, "default_reader", lambda: reader)
    monkeypatch.setattr(paddle_engine, "configured_version", lambda: PADDLE_ENGINE)
    return reader


def run(photo=None, **kwargs):
    photo = panel_photo()[0] if photo is None else photo
    return improved.run_improved(photo, evidence_id="e-1", sha256="abc", **kwargs)


def test_engine_defaults_to_paddle(monkeypatch):
    """組長 10/17 定案：沒設（或空白）預設 Paddle；只有明確寫 tesseract 才用 Tesseract；其他值照預設。"""
    monkeypatch.delenv(improved.OCR_ENGINE_ENV, raising=False)
    assert improved.ocr_engine_choice() == "paddle"
    for value, engine in (("", "paddle"), (" Paddle ", "paddle"), ("tesseract", "tesseract"), (" Tesseract ", "tesseract"),
                          ("something-else", "paddle")):
        monkeypatch.setenv(improved.OCR_ENGINE_ENV, value)
        assert improved.ocr_engine_choice() == engine, value


def test_default_mode_runs_the_paddle_pipeline(paddle_mode, monkeypatch):
    """沒設引擎：跑的就是驗收過的 Paddle 管線（版本跟明確設 paddle 一模一樣）。"""
    explicit = run().model_version
    monkeypatch.delenv(improved.OCR_ENGINE_ENV, raising=False)
    default = run()
    assert default.model_version == explicit and "+fallback" not in default.model_version
    assert default.model_version.endswith("+thr-e9b-1") and "engine_fallback" not in default.details


def test_tesseract_mode_is_unchanged(monkeypatch):
    """明確設 tesseract：用 Tesseract（這裡換成假的）、照樣做點陣重認、品質版本是 quality-v5、門檻是 improved_thresholds.json。"""
    monkeypatch.setenv(improved.OCR_ENGINE_ENV, "tesseract")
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
    """傳進來的讀字函式出錯 → 回 None，不影響原本的結果（Paddle 本身壞了另外處理，見 test_paddle_failure_in_text_screen_*）。"""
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
    monkeypatch.setenv(improved.OCR_ENGINE_ENV, "tesseract")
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


# ---------------------------------------------------------------------------
# 組長 10/14（PR #99 複查）第 1 點：Paddle 故障退回 Tesseract 時，要恢復 Tesseract 的完整管線
# （點陣重辨識、Tesseract 的模糊門檻與信心門檻），版本照實記。
# 之前只把讀字器換成 Tesseract，Paddle 的設定（不重認、門檻）照用：M2-CLEAN-001 的 SAT 12.0 輸出成 12.8。
# ---------------------------------------------------------------------------

def broken_paddle(monkeypatch):
    """RTU_OCR_ENGINE=paddle，但 Paddle 一讀字就出錯。回傳呼叫次數的清單。"""
    monkeypatch.setenv(improved.OCR_ENGINE_ENV, "paddle")
    calls = []

    def read(pixels):
        calls.append(pixels.shape)
        raise RuntimeError("paddle crashed")

    monkeypatch.setattr(paddle_engine, "default_reader", lambda: read)
    monkeypatch.setattr(paddle_engine, "configured_version", lambda: PADDLE_ENGINE)
    return calls


def test_paddle_failure_runs_the_full_tesseract_pipeline(monkeypatch):
    """Paddle 出錯 → 整張照片改走 Tesseract 管線：做點陣重認、品質 quality-v5、psm6、Tesseract 門檻檔；版本標 +fallback。"""
    paddle_calls = broken_paddle(monkeypatch)
    tesseract = fake_ocr()
    monkeypatch.setattr(improved, "_default_ocr", tesseract)
    rereads = []
    monkeypatch.setattr(improved, "reread_fields", lambda image, words: rereads.append(1) or (list(words), []))
    result = run()
    assert paddle_calls and tesseract.calls and rereads
    assert "+tesseract-5.5.0+fallback+psm6+" in result.model_version
    assert f"+{quality.QUALITY_VERSION}+" in result.model_version
    assert result.model_version.endswith("+" + improved.load_thresholds().version)
    assert result.data["text_source"]["engine"] == "tesseract-5.5.0+fallback"
    assert result.data["tesseract_text"] == result.data["raw_text"]
    assert "paddle crashed" in result.details["engine_fallback"]["error"]
    assert result.details["engine_fallback"]["from"] == PADDLE_ENGINE


def test_paddle_failure_in_text_screen_also_falls_back(monkeypatch):
    """找不到螢幕、用整張照片讀字推螢幕框時 Paddle 出錯 → 一樣整張改走 Tesseract（Tesseract 不推螢幕框，照樣要求重拍）。"""
    broken_paddle(monkeypatch)
    monkeypatch.setattr(improved, "_default_ocr", fake_ocr())
    monkeypatch.setattr(screen, "find_screen", lambda pixels: screen.ScreenResult(quad=None, text_marks=0,
                                                                                  char_height=0.0, candidates=0))

    def whole_photo_broken(pixels):
        raise RuntimeError("paddle crashed")

    monkeypatch.setattr(paddle_engine, "whole_photo_reader", lambda: whole_photo_broken)
    result = run()
    assert result.data["quality_status"] == "needs_recapture"
    assert "+tesseract-" in result.model_version and "+fallback+" in result.model_version
    assert f"+{quality.QUALITY_VERSION}+" in result.model_version and improved.TEXT_SCREEN_VERSION not in result.model_version


def test_paddle_failure_keeps_the_manual_screen_region(monkeypatch):
    """人工框選螢幕時 Paddle 出錯 → Tesseract 用同一個人工框，screen_source 仍是 manual。"""
    broken_paddle(monkeypatch)
    monkeypatch.setattr(improved, "_default_ocr", fake_ocr())
    photo, corners = panel_photo()
    result = run(photo, screen_region=np.float32(corners))
    assert result.data["screen_source"] == "manual"
    assert f"+{improved.MANUAL_SCREEN_VERSION}+" in result.model_version and "+fallback+" in result.model_version


def test_paddle_failure_on_a_development_photo_matches_tesseract_mode(monkeypatch):
    """
    真的 Tesseract、開發照片 M2-CLEAN-001（組長用這張重現：SAT 12.0 被輸出成 12.8、RAT 22.0 變 22.6）：
    Paddle 出錯退回後，輸出要跟 Tesseract 模式完全一樣（SAT 12.0、RAT 22.0），只差版本多 +fallback。
    """
    if not shutil.which("tesseract"):
        pytest.skip("沒有安裝 Tesseract")
    path = Path(__file__).resolve().parents[4] / "data_factory/releases/draft-v001/m2/images/clean/m2_clean_001.png"
    pixels = decode_image(path.read_bytes())
    monkeypatch.setenv(improved.OCR_ENGINE_ENV, "tesseract")
    expected = run(pixels)
    broken_paddle(monkeypatch)
    result = run(pixels)
    values = {reading["name"]: reading["value"] for reading in result.data["readings"]}
    assert values["SAT"] == 12.0 and values["RAT"] == 22.0
    assert result.data["readings"] == expected.data["readings"]
    assert result.data["recognized_text"] == expected.data["recognized_text"]
    assert result.model_version == expected.model_version.replace("+psm6+", "+fallback+psm6+")


# ---------------------------------------------------------------------------
# 組長 10/14 第 2 點：raw_text 保留 OCR 原文。Paddle 讀到「0ad 35 x」時，raw_text 照原文，
# 形近字修正（fieldfix-v1）的結果只放在 recognized_text，每個改過的字記在 text_rereads（原字、修正後、方法）。
# ---------------------------------------------------------------------------

def test_paddle_raw_text_keeps_the_original_and_fixes_are_recorded(monkeypatch):
    monkeypatch.setenv(improved.OCR_ENGINE_ENV, "paddle")
    lines = [["RTU", "CONTROL"], ["ALARM", "E07"], ["SAT", "12.4", "C"], ["0ad", "35", "x"]]
    monkeypatch.setattr(paddle_engine, "default_reader", lambda: fake_ocr(lines, engine=PADDLE_READER))
    monkeypatch.setattr(paddle_engine, "configured_version", lambda: PADDLE_ENGINE)
    result = run()
    data = result.data
    assert "0ad 35 x" in data["raw_text"]
    assert "OAD 35 %" in data["recognized_text"] and "0ad" not in data["recognized_text"]
    assert {"name": "OAD", "value": 35, "unit": "%"}.items() <= next(
        r for r in data["readings"] if r["name"] == "OAD").items()
    fixes = {item["field"]: item for item in data["text_rereads"]}
    assert set(fixes) == {"OAD.name", "OAD.unit"}
    assert (fixes["OAD.name"]["engine_text"], fixes["OAD.name"]["candidate_text"]) == ("0ad", "OAD")
    assert (fixes["OAD.unit"]["engine_text"], fixes["OAD.unit"]["candidate_text"]) == ("x", "%")
    assert all(item["method"] == paddle_engine.FIELD_FIX_VERSION and item["adopted"] for item in fixes.values())
    assert fixes["OAD.name"]["position"] == {"line": 3, "word": 0}
    assert data["text_source"]["reread"] == paddle_engine.FIELD_FIX_VERSION
    assert data["text_source"]["engine"] == PADDLE_ENGINE
    # model_version 跟修正前同一個字串（形近字修正本來就寫在引擎那一段；沒有點陣重認 → reread-none）
    assert f"+{PADDLE_ENGINE}+reread-none+" in result.model_version


def test_paddle_without_fixes_has_no_reread_records(paddle_mode):
    result = run()
    assert result.data["text_rereads"] == [] and result.data["text_source"]["reread"] is None
    assert result.data["raw_text"] == result.data["recognized_text"]
