"""
baseline 流程（baseline.py）：組出契約第 4.2 節的欄位、版本字串、整體信心。
用假的 OCR 函式，不需要裝 Tesseract（真的 Tesseract 在 test_ocr_engine.py 測）。

    pytest app/modules/evidence_ocr/tests/test_baseline.py -q
"""

import json

from app.modules.evidence_ocr import baseline, ocr_engine
from app.modules.evidence_ocr.ocr_engine import OcrOutput, OcrWord
from app.modules.evidence_ocr.tests.contract_checks import OCR_FIELDS, assert_ocr_data
from app.modules.evidence_ocr.tests.m2_images import png_bytes, text_image


def fake_ocr(*texts_and_confidences, line_of=lambda index: 1):
    """
    做一個假的 OCR 函式：不管給什麼圖，都回傳這幾個字。
    字排成一排，每個寬 50 px、間隔 10 px；line_of(第幾個字) 決定它在第幾行。
    """
    word_list = [OcrWord(text=text, confidence=conf, bbox=[i * 60, 10, i * 60 + 50, 30], line_id=(1, 1, line_of(i)))
                 for i, (text, conf) in enumerate(texts_and_confidences)]

    def read(_pixels):
        return OcrOutput(words=word_list, raw_text=" ".join(t for t, _ in texts_and_confidences),
                         engine_version="tesseract-5.5.0")
    return read


def test_result_has_every_contract_field():
    ocr = fake_ocr(("ALARM", 0.9), ("E07", 0.8), ("SAT", 0.9), ("12.4", 0.6), ("C", 0.9))
    result = baseline.run_baseline(text_image("x"), evidence_id="e-1", sha256="abc", ocr=ocr)
    assert OCR_FIELDS <= result.data.keys()
    assert_ocr_data(result.data, 1100, 160)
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
    assert result.model_version == "baseline-raw+tesseract-5.5.0+text-v1+regex-v2", "引擎版本照 OCR 實際回報的，不是寫死"
    assert result.processing_ms >= 0


def test_text_fields_are_the_engine_text_without_rereads():
    """
    baseline 沒有點陣重辨識（組長 10/10 第 E 點）：recognized_text 就是引擎讀到的字照行接起來，
    tesseract_text 等於 raw_text，text_rereads 是空的，text_source 寫明沒有前處理、沒有重辨識。
    """
    ocr = fake_ocr(("ALARM", 0.95), ("E07", 0.8), ("SAT", 0.9), ("12.4", 0.6), ("C", 0.9),
                   line_of=lambda index: 1 if index < 2 else 2)
    data = baseline.run_baseline(text_image("x"), evidence_id="e", sha256="s", ocr=ocr).data
    assert_ocr_data(data, 1100, 160)
    assert data["recognized_text"] == "ALARM E07\nSAT 12.4 C"
    assert data["normalized_text"] == "ALARM E07 SAT 12.4 C"
    assert data["tesseract_text"] == data["raw_text"] and data["text_rereads"] == []
    assert data["text_source"] == {"engine": "tesseract-5.5.0", "engine_mode": f"psm{ocr_engine.OCR_PAGE_SEGMENTATION_MODE}",
                                   "preprocess": None, "reread": None, "composer": "text-v1"}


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


# ---------- 10/5 新增：alarm_box、text_blocks（組長確認的格式） ----------

def test_alarm_box_frames_only_the_code_word():
    """alarm_box 只框警報碼那個字（第 2 個字 E07：x 60～110），不含前面的 ALARM。"""
    ocr = fake_ocr(("ALARM", 0.95), ("E07", 0.8))
    data = baseline.run_baseline(text_image("x"), evidence_id="e", sha256="s", ocr=ocr).data
    assert data["alarm_box"] == [60, 10, 110, 30]


def test_no_alarm_means_no_alarm_box():
    data = baseline.run_baseline(text_image("x"), evidence_id="e", sha256="s",
                                 ocr=fake_ocr(("ALARM", 0.9), ("NONE", 0.9))).data
    assert data["alarm_code"] is None and data["alarm_box"] is None
    assert_ocr_data(data, 1100, 160)


def test_text_blocks_are_one_per_line_with_lowest_confidence():
    """第 0、1 個字在第 1 行，第 2～4 個字在第 2 行；行的信心取最低、框取外框。"""
    ocr = fake_ocr(("ALARM", 0.95), ("E07", 0.8), ("SAT", 0.9), ("12.4", 0.6), ("C", 0.9),
                   line_of=lambda index: 1 if index < 2 else 2)
    blocks = baseline.run_baseline(text_image("x"), evidence_id="e", sha256="s", ocr=ocr).data["text_blocks"]
    assert blocks == [
        {"text": "ALARM E07", "confidence": 0.8, "bbox": [0, 10, 110, 30]},
        {"text": "SAT 12.4 C", "confidence": 0.6, "bbox": [120, 10, 290, 30]},
    ]


def test_no_words_means_empty_text_blocks():
    data = baseline.run_baseline(text_image("x"), evidence_id="e", sha256="s", ocr=fake_ocr()).data
    assert data["text_blocks"] == [] and data["alarm_box"] is None
    assert_ocr_data(data, 1100, 160)


def test_boxes_never_go_outside_the_image():
    """組長規則 1：OCR 給的框就算超出圖片（例如 -5 或比寬度還大），輸出時也要裁到圖片裡。"""
    def ocr_with_bad_boxes(_pixels):
        words = [OcrWord("ALARM", 0.9, [-5, -3, 60, 30], (1, 1, 1)),
                 OcrWord("E07", 0.9, [70, 10, 5000, 999], (1, 1, 1))]
        return OcrOutput(words=words, raw_text="ALARM E07", engine_version="tesseract-5.5.0")
    data = baseline.run_baseline(text_image("x", 300, 200), evidence_id="e", sha256="s", ocr=ocr_with_bad_boxes).data
    assert data["alarm_box"] == [70, 10, 300, 200]
    assert data["text_blocks"][0]["bbox"] == [0, 0, 300, 200]
    assert_ocr_data(data, 300, 200)
