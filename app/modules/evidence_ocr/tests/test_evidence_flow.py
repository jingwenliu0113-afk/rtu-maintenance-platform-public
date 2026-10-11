"""
完整流程：上傳 → 辨識（baseline）→ 查詢 → 列表（docs/02 第 5.1 節）。

OCR 換成假的（固定回傳一組字），這樣每台電腦都能跑，而且結果固定；
真的 Tesseract 在 test_ocr_engine.py 另外測。上傳的圖存在暫存資料夾。

    pytest app/modules/evidence_ocr/tests/test_evidence_flow.py -q
"""

import pytest
from fastapi.testclient import TestClient

from app.common.schemas import ErrorEnvelope, SuccessEnvelope
from app.modules.evidence_ocr import evidence_store, ocr_engine, router
from app.modules.evidence_ocr.ocr_engine import OcrEngineError, OcrOutput, OcrWord
from app.modules.evidence_ocr.tests.contract_checks import assert_ocr_data
from app.modules.evidence_ocr.tests.m2_images import png_bytes
from app.modules.evidence_ocr.tests.test_router import app

CASE_ID = "33333333-3333-4333-8333-333333333333"


def fake_tesseract(_pixels):
    """假的 OCR：每次都讀到兩行，第 1 行「ALARM E07」、第 2 行「SAT 12.4 C」。"""
    texts = [("ALARM", 0.95), ("E07", 0.85), ("SAT", 0.9), ("12.4", 0.7), ("C", 0.9)]
    words = [OcrWord(text=t, confidence=c, bbox=[i * 60, 10, i * 60 + 50, 30], line_id=(1, 1, 1 if i < 2 else 2))
             for i, (t, c) in enumerate(texts)]
    return OcrOutput(words=words, raw_text="ALARM E07\nSAT 12.4 C", engine_version="tesseract-5.5.0")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(ocr_engine, "run_tesseract", fake_tesseract)
    monkeypatch.setattr(router, "OCR_METHOD", "baseline")   # 這裡測流程，固定用 baseline（改良版另外在 test_improved.py 測）


@pytest.fixture
def reporter() -> TestClient:
    browser = TestClient(app)
    assert browser.post("/api/v1/demo/session", json={"account_id": "reporter_a"}).status_code == 200
    return browser


def upload(browser: TestClient, case_id: str = CASE_ID) -> str:
    response = browser.post(f"/api/v1/cases/{case_id}/evidence/images",
                            files={"file": ("panel.png", png_bytes(), "image/png")})
    assert response.status_code == 201, response.text
    return response.json()["data"]["evidence_id"]


def test_upload_then_ocr_returns_contract_fields(reporter):
    evidence_id = upload(reporter)
    response = reporter.post(f"/api/v1/evidence/{evidence_id}/ocr")
    assert response.status_code == 200, response.text
    envelope = SuccessEnvelope.model_validate(response.json())
    assert (envelope.case_id, envelope.module, envelope.status) == (CASE_ID, "evidence_ocr", "success")
    assert envelope.needs_human_review is True
    assert envelope.model_version == "baseline-raw+tesseract-5.5.0+text-v1+regex-v2"
    data = envelope.data
    assert data["evidence_id"] == evidence_id
    assert data["alarm_code"] == "E07"
    assert data["readings"][0] | {"bbox": None} == {"name": "SAT", "value": 12.4, "unit": "C", "confidence": 0.7,
                                                    "bbox": None}
    assert data["field_confidence"] == {"alarm_code": 0.85, "SAT": 0.7}
    assert data["raw_text"] == "ALARM E07\nSAT 12.4 C" and data["normalized_text"] == "ALARM E07 SAT 12.4 C"
    assert envelope.evidence[0].id == evidence_id
    assert data["alarm_box"] == [60, 10, 110, 30], "只框 E07 那個字"
    assert [block["text"] for block in data["text_blocks"]] == ["ALARM E07", "SAT 12.4 C"]
    assert_ocr_data(data, 640, 360)


def test_get_before_ocr_has_empty_ocr_fields(reporter):
    evidence_id = upload(reporter)
    data = reporter.get(f"/api/v1/evidence/{evidence_id}").json()["data"]
    assert data["evidence_id"] == evidence_id and data["width"] == 640
    assert data["alarm_code"] is None and data["readings"] == [] and data["review_status"] == "unreviewed"
    assert data["alarm_box"] is None and data["text_blocks"] == []
    assert "file_path" not in data, "不對外透露電腦上的檔案路徑"


def test_get_after_ocr_has_metadata_and_latest_result(reporter):
    evidence_id = upload(reporter)
    reporter.post(f"/api/v1/evidence/{evidence_id}/ocr")
    response = reporter.get(f"/api/v1/evidence/{evidence_id}")
    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.data["alarm_code"] == "E07" and envelope.data["filename"] == "panel.png"
    assert envelope.model_version.startswith("baseline-raw+")


def test_rerunning_ocr_keeps_every_result(reporter):
    evidence_id = upload(reporter)
    reporter.post(f"/api/v1/evidence/{evidence_id}/ocr")
    reporter.post(f"/api/v1/evidence/{evidence_id}/ocr")
    assert len(evidence_store.load_record(evidence_id)["ocr_results"]) == 2


def test_list_case_evidence_shows_uploaded_items(reporter):
    first, second = upload(reporter), upload(reporter)
    reporter.post(f"/api/v1/evidence/{first}/ocr")
    other_case = upload(reporter, "44444444-4444-4444-8444-444444444444")
    data = reporter.get(f"/api/v1/cases/{CASE_ID}/evidence").json()["data"]
    assert [item["evidence_id"] for item in data["items"]] == [first, second] and data["total"] == 2
    assert [item["alarm_code"] for item in data["items"]] == ["E07", None]
    assert other_case not in [item["evidence_id"] for item in data["items"]]


def test_engine_failure_is_retryable_and_keeps_the_image(reporter, monkeypatch):
    """docs/02 第 10 節：OCR 引擎不能用時回可重試的錯誤，原圖和 evidence_id 都還在，修好後可以直接重試。"""
    evidence_id = upload(reporter)

    def broken(_pixels):
        raise OcrEngineError("OCR_ENGINE_UNAVAILABLE", "找不到本機 OCR 引擎")
    monkeypatch.setattr(ocr_engine, "run_tesseract", broken)
    response = reporter.post(f"/api/v1/evidence/{evidence_id}/ocr")
    assert response.status_code == 503
    error = ErrorEnvelope.model_validate(response.json()).error
    assert (error.code, error.retryable) == ("OCR_ENGINE_UNAVAILABLE", True)
    assert evidence_store.load_record(evidence_id)["ocr_results"] == []

    monkeypatch.setattr(ocr_engine, "run_tesseract", fake_tesseract)
    assert reporter.post(f"/api/v1/evidence/{evidence_id}/ocr").status_code == 200


def test_unknown_uuid_is_not_found(reporter):
    missing = "55555555-5555-4555-8555-555555555555"
    for response in (reporter.post(f"/api/v1/evidence/{missing}/ocr"), reporter.get(f"/api/v1/evidence/{missing}")):
        assert response.status_code == 404
        assert ErrorEnvelope.model_validate(response.json()).error.code == "EVIDENCE_NOT_FOUND"
