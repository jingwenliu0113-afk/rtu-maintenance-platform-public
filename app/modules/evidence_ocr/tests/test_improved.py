"""
改良版流程（improved.py）：品質擋下、信心門檻、讀不懂就不輸出、框映回原圖、版本字串，以及 API 端點改用改良版。
OCR 換成假的（固定回傳一組字），不需要裝 Tesseract；照片是測試裡現做的假面板。

    pytest app/modules/evidence_ocr/tests/test_improved.py -q
"""

import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.common.schemas import SuccessEnvelope
from app.modules.evidence_ocr import evidence_store, improved, ocr_engine, preprocess, quality, router, screen
from app.modules.evidence_ocr.ocr_engine import OcrOutput, OcrWord
from app.modules.evidence_ocr.tests.contract_checks import assert_ocr_data
from app.modules.evidence_ocr.tests.m2_images import panel_photo, png_bytes
from app.modules.evidence_ocr.tests.test_router import app

LOW = improved.Thresholds(alarm_code=0.0, reading=0.0, version="thr-test")
HIGH = improved.Thresholds(alarm_code=0.9, reading=0.9, version="thr-test")
PANEL_TEXT = [["RTU", "CONTROL"], ["ALARM", "E07"], ["SAT", "12.4", "C"], ["RAT", "22.0", "C"]]


def fake_ocr(lines=PANEL_TEXT, confidence=0.95, engine="tesseract-5.5.0"):
    """
    假的 OCR：不管給什麼圖，都回傳這幾行字。框放在「轉正後的圖」裡（每行高 40、從補邊後開始），
    這樣改良版映回原圖時，框會落在面板上。
    """
    calls = []

    def read(image: np.ndarray) -> OcrOutput:
        calls.append(image.shape)
        words = []
        for row, line in enumerate(lines):
            for col, text in enumerate(line):
                x, y = preprocess.PADDING + 30 + col * 120, preprocess.PADDING + 30 + row * 60
                conf = confidence(text) if callable(confidence) else confidence
                words.append(OcrWord(text=text, confidence=conf, bbox=[x, y, x + 100, y + 40], line_id=(1, 1, row)))
        return OcrOutput(words=words, raw_text="\n".join(" ".join(line) for line in lines), engine_version=engine)

    read.calls = calls
    return read


def run(photo=None, **kwargs):
    photo = panel_photo()[0] if photo is None else photo
    return improved.run_improved(photo, evidence_id="e-1", sha256="abc", **kwargs)


# ---------- 可讀的照片 ----------

def test_readable_panel_outputs_contract_fields_with_boxes_on_the_original_photo():
    result = run(ocr=fake_ocr(), thresholds=LOW)
    assert result.status == "success"
    assert_ocr_data(result.data, 1280, 960)
    data = result.data
    assert (data["quality_status"], data["alarm_code"]) == ("readable", "E07")
    assert [r["name"] for r in data["readings"]] == ["SAT", "RAT"]
    assert data["screen_region"] is not None and len(data["screen_region"]) == 4
    # 面板在原圖 (320, 240)～(960, 600)：映回原圖的框要落在面板裡
    x0, y0, x1, y1 = data["alarm_box"]
    assert 320 <= x0 < x1 <= 960 and 240 <= y0 < y1 <= 600


def test_model_version_names_every_stage():
    result = run(ocr=fake_ocr(), thresholds=LOW)
    assert result.model_version == (f"improved+{screen.SCREEN_VERSION}+{quality.QUALITY_VERSION}+"
                                    f"{preprocess.PREPROCESS_VERSION}+tesseract-5.5.0+psm6+regex-v2+gate-v2+thr-test")


# ---------- 信心門檻與讀不懂的欄位：不輸出、標示人工確認 ----------

def test_low_confidence_alarm_is_withheld_and_flagged():
    result = run(ocr=fake_ocr(confidence=0.6), thresholds=HIGH)
    assert result.data["alarm_code"] is None and result.data["alarm_box"] is None
    assert "alarm_code" not in result.data["field_confidence"]
    assert result.status == "needs_review"
    assert any("低於門檻" in warning for warning in result.warnings)
    assert result.candidates["alarm_code"] == "E07", "套門檻前的候選要留著（calibrate.py 選門檻用）"


def test_unreadable_alarm_code_is_not_guessed():
    """OCR 讀成「E0?」：不能用規則改成 E07（docs/02 第 7.2 節第 3 點），alarm_code 要是 null。"""
    lines = [["ALARM", "E0?"], ["SAT", "12.4", "C"]]
    result = run(ocr=fake_ocr(lines), thresholds=LOW)
    assert result.data["alarm_code"] is None
    assert result.status == "needs_review"
    assert "ALARM E0?" in result.data["raw_text"], "原始文字照樣保留，讓人工對照"
    assert result.details["withheld"][0] == {"field": "alarm_code", "reason": "unparseable"}


def test_alarm_none_is_not_flagged():
    result = run(ocr=fake_ocr([["ALARM", "NONE"], ["SAT", "12.4", "C"]]), thresholds=LOW)
    assert result.data["alarm_code"] is None and result.status == "success"


def test_missing_alarm_line_is_flagged():
    result = run(ocr=fake_ocr([["SAT", "12.4", "C"], ["RAT", "22.0", "C"]]), thresholds=LOW)
    assert result.status == "needs_review"
    assert result.details["withheld"][0]["reason"] == "alarm_line_not_found"


def test_two_different_alarm_codes_are_a_conflict():
    result = run(ocr=fake_ocr([["ALARM", "E07"], ["ALARM", "E12"], ["SAT", "1", "C"]]), thresholds=LOW)
    assert result.data["alarm_code"] is None
    assert result.details["withheld"][0]["reason"] == "conflict"


def test_alarm_none_together_with_an_alarm_code_is_a_conflict():
    """
    組長 10/11（ALARM NONE 與 E 碼衝突，回補 #63）：畫面同時讀到「ALARM NONE」和「ALARM E07」是互相矛盾，
    不能輸出 E07、也不能當成沒有警報；警報碼不輸出、標 needs_review、交人工對照原圖（gate-v2）。
    """
    result = run(ocr=fake_ocr([["ALARM", "NONE"], ["ALARM", "E07"], ["SAT", "12.4", "C"]]), thresholds=LOW)
    assert result.data["alarm_code"] is None and result.data["alarm_box"] is None
    assert result.status == "needs_review"
    withheld = next(item for item in result.details["withheld"] if item["field"] == "alarm_code")
    assert withheld == {"field": "alarm_code", "reason": "conflict", "candidates": ["E07", "NONE"]}
    assert any("ALARM NONE" in warning for warning in result.warnings)


def test_alarm_none_together_with_an_unreadable_alarm_line_is_a_conflict():
    """「ALARM NONE」加上讀不懂的「ALARM E0?」：不能因為有 NONE 就當成沒有警報（之前會 status=success）。"""
    result = run(ocr=fake_ocr([["ALARM", "NONE"], ["ALARM", "E0?"], ["SAT", "12.4", "C"]]), thresholds=LOW)
    assert result.data["alarm_code"] is None
    assert result.status == "needs_review"
    withheld = next(item for item in result.details["withheld"] if item["field"] == "alarm_code")
    assert withheld["reason"] == "conflict" and "NONE" in withheld["candidates"]


def test_alarm_none_conflict_is_withheld_even_with_threshold_zero():
    """門檻 0 的回歸測試：衝突跟信心無關，門檻 0.00 時也不能輸出。"""
    zero = improved.Thresholds(alarm_code=0.0, reading=0.0, version="thr-zero")
    result = run(ocr=fake_ocr([["ALARM", "NONE"], ["ALARM", "E07"], ["SAT", "12.4", "C"]]), thresholds=zero)
    assert result.data["alarm_code"] is None and result.status == "needs_review"


def test_gate_version_records_the_alarm_none_conflict_rule():
    assert improved.GATE_VERSION == "gate-v2"


def test_low_confidence_reading_is_dropped_others_kept():
    confidence = {"12.4": 0.5}.get
    result = run(ocr=fake_ocr(confidence=lambda text: confidence(text, 0.95)),
                 thresholds=improved.Thresholds(alarm_code=0.0, reading=0.8))
    assert [r["name"] for r in result.data["readings"]] == ["RAT"]
    assert result.status == "needs_review"


# ---------- 品質不合格：照契約第 5.3 節回應 ----------

def test_blank_photo_is_rejected_without_running_ocr():
    ocr = fake_ocr()
    result = run(np.full((360, 640, 3), 15, np.uint8), ocr=ocr, thresholds=LOW)
    assert ocr.calls == [], "不能用的照片不讀字"
    data = result.data
    assert (data["quality_status"], data["quality_issues"]) == ("needs_recapture", ["blank"])
    assert data["alarm_code"] is None and data["readings"] == [] and data["field_confidence"] == {}
    assert result.status == "needs_review" and result.confidence is None
    assert result.warnings[0] == improved.NEEDS_RECAPTURE_WARNING
    assert quality.ADVICE["blank"] in result.warnings
    assert_ocr_data(data, 640, 360)


def test_panel_without_equipment_words_keeps_no_text():
    """讀不到任何設備關鍵字、像字的區塊又少 → unrelated，不保留任何文字（docs/02 第 10 節）。"""
    photo = panel_photo(lines=("MEETING", "ROOM"))[0]
    result = run(photo, ocr=fake_ocr([["MEETING"], ["ROOM"]]), thresholds=LOW)
    assert result.data["quality_status"] == "unrelated"
    assert result.data["raw_text"] == "" and result.data["text_blocks"] == []
    assert result.warnings[0] == improved.UNRELATED_WARNING


# ---------- 門檻檔 ----------

def test_missing_threshold_file_falls_back_to_safe_default(tmp_path):
    assert improved.load_thresholds(tmp_path / "none.json") is improved.SAFE_DEFAULT_THRESHOLDS


def test_threshold_file_is_read(tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps({"version": "thr-x", "alarm_code": 0.4, "reading": 0.7}), encoding="utf-8")
    thresholds = improved.load_thresholds(path)
    assert (thresholds.alarm_code, thresholds.reading, thresholds.version) == (0.4, 0.7, "thr-x")


def test_committed_threshold_file_was_chosen_on_validation():
    content = json.loads(improved.THRESHOLDS_FILE.read_text(encoding="utf-8"))
    assert content["selected_on"] == "validation"
    assert "holdout" not in json.dumps(content["candidates"]).lower()


# ---------- API：OCR 端點改用改良版 ----------

@pytest.fixture
def reporter(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(ocr_engine, "run_tesseract", lambda *_a, **_k: pytest.fail("空白照片不應該讀字"))
    browser = TestClient(app)
    assert browser.post("/api/v1/demo/session", json={"account_id": "reporter_a"}).status_code == 200
    return browser


def test_ocr_endpoint_asks_for_recapture_on_a_blank_photo(reporter):
    assert router.OCR_METHOD == "improved"
    case_id = "33333333-3333-4333-8333-333333333333"
    uploaded = reporter.post(f"/api/v1/cases/{case_id}/evidence/images",
                             files={"file": ("blank.png", png_bytes(), "image/png")})
    evidence_id = uploaded.json()["data"]["evidence_id"]
    response = reporter.post(f"/api/v1/evidence/{evidence_id}/ocr")
    assert response.status_code == 200, response.text
    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.status == "needs_review" and envelope.needs_human_review is True
    assert envelope.data["quality_status"] == "needs_recapture"
    assert envelope.data["alarm_code"] is None and envelope.data["readings"] == []
    assert envelope.warnings and envelope.model_version.startswith("improved+")
    # 查詢（GET）回傳同一個 status；追溯細節（details）只存在紀錄裡、不放進回應
    got = reporter.get(f"/api/v1/evidence/{evidence_id}").json()
    assert got["status"] == "needs_review" and "details" not in got["data"]
    assert evidence_store.load_record(evidence_id)["ocr_results"][-1]["details"]["quality_metrics"]
