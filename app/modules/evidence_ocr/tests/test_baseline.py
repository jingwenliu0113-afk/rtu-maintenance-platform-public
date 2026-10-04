"""
baseline 流程（baseline.py）：組出契約第 4.2 節的欄位、版本字串、整體信心。
用假的 OCR 函式，不需要裝 Tesseract（真的 Tesseract 在 test_ocr_engine.py 測）。

    pytest app/modules/evidence_ocr/tests/test_baseline.py -q
"""

import json

from app.modules.evidence_ocr import baseline, ocr_engine
from app.modules.evidence_ocr.ocr_engine import OcrOutput, OcrWord
from app.modules.evidence_ocr.tests.m2_images import png_bytes, text_image

CONTRACT_FIELDS = {"evidence_id", "sha256", "quality_status", "quality_issues", "screen_region", "raw_text",
                   "normalized_text", "alarm_code", "readings", "field_confidence", "review_status"}


def fake_ocr(*texts_and_confidences):
    """做一個假的 OCR 函式：不管給什麼圖，都回傳這幾個字。"""
    word_list = [OcrWord(text=text, confidence=conf, bbox=[i * 60, 10, i * 60 + 50, 30], line_id=(1, 1, 1))
                 for i, (text, conf) in enumerate(texts_and_confidences)]

    def read(_pixels):
        return OcrOutput(words=word_list, raw_text=" ".join(t for t, _ in texts_and_confidences),
                         engine_version="tesseract-5.5.0")
    return read


def test_result_has_every_contract_field():
    ocr = fake_ocr(("ALARM", 0.9), ("E07", 0.8), ("SAT", 0.9), ("12.4", 0.6), ("C", 0.9))
    result = baseline.run_baseline(text_image("x"), evidence_id="e-1", sha256="abc", ocr=ocr)
    assert CONTRACT_FIELDS <= result.data.keys()
    assert (result.data["evidence_id"], result.data["sha256"]) == ("e-1", "abc")
    assert result.data["alarm_code"] == "E07"
    assert result.data["readings"] == [{"name": "SAT", "value": 12.4, "unit": "C", "confidence": 0.6,
                                        "bbox": [120, 10, 290, 30]}]
    assert result.data["field_confidence"] == {"alarm_code": 0.8, "SAT": 0.6}
    assert result.confidence == 0.7, "各欄位信心的平均"


def test_baseline_does_no_quality_check_or_screen_finding():
    """docs/02 第 7.1 節：baseline 不做品質拒絕、不找螢幕，一律提醒人工確認。"""
    result = baseline.run_baseline(text_image("x"), evidence_id="e", sha256="s", ocr=fake_ocr())
    assert result.data["quality_status"] == "readable" and result.data["quality_issues"] == []
    assert result.data["screen_region"] is None
    assert result.data["review_status"] == "unreviewed"
    assert result.warnings == [baseline.BASELINE_WARNING]


def test_nothing_found_means_no_confidence():
    result = baseline.run_baseline(text_image("x"), evidence_id="e", sha256="s", ocr=fake_ocr(("hello", 0.9)))
    assert result.data["alarm_code"] is None and result.data["readings"] == []
    assert result.confidence is None


def test_model_version_names_method_engine_and_rules():
    result = baseline.run_baseline(text_image("x"), evidence_id="e", sha256="s", ocr=fake_ocr())
    assert result.model_version == "baseline-raw+tesseract-5.5.0+regex-v1"
    assert result.processing_ms >= 0


def test_default_ocr_is_the_local_engine(monkeypatch):
    """沒有指定 ocr 時用 ocr_engine.run_tesseract（測試裡換成假的，確認真的有呼叫它）。"""
    monkeypatch.setattr(ocr_engine, "run_tesseract", fake_ocr(("ALARM", 0.9), ("E31", 0.9)))
    assert baseline.run_baseline(text_image("x"), evidence_id="e", sha256="s").data["alarm_code"] == "E31"


def test_command_line_prints_json(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(ocr_engine, "run_tesseract", fake_ocr(("ALARM", 0.9), ("E12", 0.9)))
    image = tmp_path / "面板.png"
    image.write_bytes(png_bytes())
    monkeypatch.setattr("sys.argv", ["baseline", str(image)])
    assert baseline.main() == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["alarm_code"] == "E12" and printed["model_version"].startswith("baseline-raw+")


def test_command_line_reports_bad_image(monkeypatch, tmp_path, capsys):
    image = tmp_path / "notes.png"
    image.write_bytes(b"not an image")
    monkeypatch.setattr("sys.argv", ["baseline", str(image)])
    assert baseline.main() == 1
    assert "UNSUPPORTED_IMAGE_TYPE" in capsys.readouterr().err
