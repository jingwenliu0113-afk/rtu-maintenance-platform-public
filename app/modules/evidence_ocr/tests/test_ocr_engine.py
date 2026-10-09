"""
OCR 引擎（ocr_engine.py）：表格整理、錯誤轉換（不需要 Tesseract），以及真的呼叫本機 Tesseract。

真的呼叫 Tesseract 的測試，規則跟組長的 tests/common/test_ocr_environment.py 一樣：
  - 這台電腦沒裝 Tesseract → 跳過
  - 設了 REQUIRE_TESSERACT=1（GitHub CI、正式 Mac）→ 沒裝就算失敗，不能跳過

    pytest app/modules/evidence_ocr/tests/test_ocr_engine.py -q
"""

import os
import shutil

import pytesseract
import pytest

from app.modules.evidence_ocr import baseline, ocr_engine
from app.modules.evidence_ocr.tests.contract_checks import assert_ocr_data
from app.modules.evidence_ocr.tests.m2_images import text_image


# ---------- 不需要 Tesseract ----------

def fake_table() -> dict[str, list]:
    """模擬 pytesseract.image_to_data 的輸出：第一列是「行」那一層（沒有文字、conf -1），後面三個字分兩行。"""
    return {
        "text": ["", "ALARM", "E07", "SAT"],
        "conf": ["-1", "96.5", "88", "70"],
        "left": [0, 10, 120, 10], "top": [0, 20, 20, 60], "width": [0, 100, 60, 70], "height": [0, 30, 30, 30],
        "block_num": [1, 1, 1, 1], "par_num": [1, 1, 1, 1], "line_num": [1, 1, 1, 2],
    }


def test_table_is_turned_into_words_with_0_to_1_confidence():
    words = ocr_engine._words_from_table(fake_table())
    assert [w.text for w in words] == ["ALARM", "E07", "SAT"], "沒有文字的版面層要跳過"
    assert [w.confidence for w in words] == [0.965, 0.88, 0.7]
    assert words[1].bbox == [120, 20, 180, 50], "left/top/width/height 換成 [x0, y0, x1, y1]"


def test_words_on_the_same_line_are_joined_with_spaces():
    assert ocr_engine._join_lines(ocr_engine._words_from_table(fake_table())) == "ALARM E07\nSAT"


def test_missing_engine_becomes_a_retryable_engine_error(monkeypatch):
    def not_installed():
        raise pytesseract.TesseractNotFoundError()
    monkeypatch.setattr(pytesseract, "get_tesseract_version", not_installed)
    with pytest.raises(ocr_engine.OcrEngineError) as error:
        ocr_engine.run_tesseract(text_image("x"))
    assert error.value.code == "OCR_ENGINE_UNAVAILABLE"


def test_timeout_becomes_an_engine_error(monkeypatch):
    def too_slow(*_args, **_kwargs):
        raise RuntimeError("Tesseract process timeout")
    monkeypatch.setattr(pytesseract, "get_tesseract_version", lambda: "5.5.0")
    monkeypatch.setattr(pytesseract, "image_to_data", too_slow)
    with pytest.raises(ocr_engine.OcrEngineError) as error:
        ocr_engine.run_tesseract(text_image("x"))
    assert error.value.code == "OCR_TIMEOUT"


# ---------- 真的呼叫本機 Tesseract ----------

@pytest.fixture(scope="module")
def tesseract_installed():
    if not shutil.which("tesseract"):
        message = "找不到 Tesseract：照 README 安裝 5.x 引擎，加入 PATH，並重新開啟終端機。"
        if os.environ.get("REQUIRE_TESSERACT") == "1":
            pytest.fail(message)
        pytest.skip(message)


def test_real_tesseract_reads_clear_text(tesseract_installed):
    output = ocr_engine.run_tesseract(text_image("ALARM E23 SAT 18.4 C"))
    assert output.engine_version.startswith("tesseract-5")
    assert "E23" in output.raw_text, output.raw_text
    assert all(0 <= word.confidence <= 1 for word in output.words)
    assert all(word.bbox[0] < word.bbox[2] and word.bbox[1] < word.bbox[3] for word in output.words)


def test_real_baseline_finds_the_alarm_code(tesseract_installed):
    """整條 baseline（真的 Tesseract＋解析）讀一張清楚的自製圖，要抽得到警報碼。"""
    result = baseline.run_baseline(text_image("ALARM E23 SAT 18.4 C"), evidence_id="e", sha256="s")
    assert result.data["alarm_code"] == "E23", result.data["raw_text"]
    assert result.model_version.startswith("baseline-raw+tesseract-5")
    assert result.model_version.endswith("+regex-v2")
    assert_ocr_data(result.data, 1100, 160)
    assert result.data["text_blocks"], "清楚的文字一定有文字區塊"
