"""
M2 五個端點（docs/02 第 5.1 節）的測試：權限、上傳檢查、假資料（Golden Case）那一筆。
真的上傳 → 辨識 → 查詢的完整流程在 test_evidence_flow.py。

M2 的 router 由組長接進 app/main.py（docs/06 第 2.1 節），還沒接上之前，
這裡自己組一個小 app：掛上共用錯誤格式、Demo 登入和 M2 的 router。

不需要資料庫。
    pytest app/modules/evidence_ocr/tests -q
"""

import asyncio
import hashlib
import io
import json
from pathlib import Path

import pytest
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient

from app.common.auth import install_demo_login
from app.common.auth import router as demo_login_router
from app.common.errors import ApiError, register_error_handlers
from app.common.schemas import ErrorEnvelope, SuccessEnvelope
from app.modules.evidence_ocr.router import (
    MAX_IMAGE_BYTES,
    MOCK_EVIDENCE_ID,
    MOCK_FILENAME,
    MOCK_SHA256,
    MOCK_SIZE_BYTES,
    READ_CHUNK_BYTES,
    _read_upload,
    router,
)
from app.modules.evidence_ocr import evidence_store
from app.modules.evidence_ocr.tests.contract_checks import OCR_FIELDS, assert_ocr_data
from app.modules.evidence_ocr.tests.m2_images import png_bytes, png_of_size

ROOT = Path(__file__).resolve().parents[4]
GOLDEN_DIR = ROOT / "fixtures" / "golden_case_001"
GOLDEN_IMAGE = GOLDEN_DIR / "inputs" / "m2_panel_alarm_E23.png"

CASE_ID = "11111111-1111-4111-8111-111111111111"
# 辨識、覆核只限報修者與主管（docs/06 第 3 節第 76 行）；上傳另外開放技師傳完工照片（組長 10/5 第 7 點）。
# 權限的完整測試在 test_access.py。
ALLOWED_ACCOUNTS = ("reporter_a", "supervisor_a")
OTHER_ACCOUNTS = ("technician_a", "auditor", "admin")
CANNOT_UPLOAD_ACCOUNTS = ("auditor", "admin")


def make_app() -> FastAPI:
    demo = FastAPI()
    register_error_handlers(demo)
    install_demo_login(demo)
    demo.include_router(demo_login_router)
    demo.include_router(router)
    return demo


app = make_app()
client = TestClient(app)


@pytest.fixture(autouse=True)
def isolated_evidence_dir(tmp_path, monkeypatch):
    """每個測試都把上傳的圖存到暫存資料夾，不會寫進真的 runtime/evidence/。"""
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    return tmp_path / "evidence"


def login(account_id=None):
    """開一個瀏覽器；有給帳號就先登入那個 Demo 帳號。"""
    browser = TestClient(app)
    if account_id:
        assert (
            browser.post(
                "/api/v1/demo/session", json={"account_id": account_id}
            ).status_code
            == 200
        )
    return browser


def assert_error(response, status_code, code):
    assert response.status_code == status_code, response.text
    envelope = ErrorEnvelope.model_validate(response.json())
    assert envelope.error.code == code
    return envelope


def upload(browser, name="panel.png", content=b"x", content_type="image/png", case_id=CASE_ID):
    return browser.post(
        f"/api/v1/cases/{case_id}/evidence/images",
        files={"file": (name, content, content_type)},
    )


def run_ocr(browser, evidence_id=MOCK_EVIDENCE_ID):
    return browser.post(f"/api/v1/evidence/{evidence_id}/ocr")


# ---------- 假資料跟 Golden Case 一致 ----------


def test_mock_data_matches_golden_case_image():
    """假資料的檔名、雜湊、大小照 Golden Case 的照片；警報碼、讀數照 golden_case.json 步驟 3。"""
    case = json.loads((GOLDEN_DIR / "golden_case.json").read_text(encoding="utf-8"))
    asset = next(a for a in case["assets"] if a["asset_id"] == "m2_panel_alarm")
    assert asset["path"] == f"inputs/{MOCK_FILENAME}"
    assert MOCK_SHA256 == asset["sha256"] == hashlib.sha256(GOLDEN_IMAGE.read_bytes()).hexdigest()
    assert MOCK_SIZE_BYTES == GOLDEN_IMAGE.stat().st_size

    expected = next(step for step in case["steps"] if step["module"] == "M2")["expected"]
    data = run_ocr(login("reporter_a")).json()["data"]
    assert data["alarm_code"] == expected["alarm_code"] == "E23"
    assert {r["name"]: r["value"] for r in data["readings"]} == expected["readings"]
    assert_ocr_data(data, 640, 360)             # Golden Case 圖片是 640×360，所有框都要在裡面
    assert data["alarm_box"] == [163, 150, 214, 171], "只框 E23 那個字（從圖片像素量出來的位置）"


def test_mock_text_fields_say_they_are_fake():
    """
    假資料的文字欄位（組長 10/10 第 E 點）：不是真的辨識，所以 text_source 寫 mock-v0、沒跑 Tesseract（null）、
    沒有重辨識；還沒辨識過的證據，文字欄位一律是空值。
    """
    data = run_ocr(login("reporter_a")).json()["data"]
    assert data["text_source"] == {"engine": "mock-v0", "engine_mode": None, "preprocess": None, "reread": None,
                                   "composer": None}
    assert data["tesseract_text"] is None and data["text_rereads"] == []
    assert data["recognized_text"].splitlines()[2] == "ALARM E23"
    from app.modules.evidence_ocr.router import EMPTY_OCR_FIELDS as empty
    assert (empty["recognized_text"], empty["tesseract_text"], empty["text_source"], empty["text_rereads"]) == (
        "", None, None, [])


# ---------- 上傳 ----------


@pytest.mark.parametrize("account_id", ALLOWED_ACCOUNTS)
def test_upload_image_saves_file_and_returns_201(account_id, isolated_evidence_dir):
    content = GOLDEN_IMAGE.read_bytes()
    response = upload(login(account_id), GOLDEN_IMAGE.name, content)
    assert response.status_code == 201, response.text

    envelope = SuccessEnvelope.model_validate(response.json())
    assert (envelope.case_id, envelope.module) == (CASE_ID, "evidence_ocr")
    data = envelope.data
    assert data["evidence_id"] != MOCK_EVIDENCE_ID, "真的上傳要產生新的 evidence_id"
    assert data["sha256"] == hashlib.sha256(content).hexdigest()
    assert (data["filename"], data["content_type"], data["size_bytes"]) == (GOLDEN_IMAGE.name, "image/png", len(content))
    assert (data["width"], data["height"]) == (640, 360)
    assert data["uploaded_by"] == account_id and data["review_status"] == "unreviewed"
    assert response.json()["evidence"][0]["sha256"] == data["sha256"]
    saved = isolated_evidence_dir / data["evidence_id"] / "original.png"
    assert saved.read_bytes() == content, "原檔一個位元組都不改"


def test_upload_without_login_returns_401():
    assert_error(upload(login()), 401, "UNAUTHORIZED")


@pytest.mark.parametrize("account_id", CANNOT_UPLOAD_ACCOUNTS)
def test_other_roles_cannot_upload(account_id):
    assert_error(upload(login(account_id)), 403, "FORBIDDEN")


def test_technician_cannot_upload_to_a_case_not_assigned_to_them():
    """技師只能傳到指派給自己的案件；看不到的案件跟不存在一樣回 404（不透露案件存不存在）。"""
    assert_error(upload(login("technician_a")), 404, "CASE_NOT_FOUND")


def test_upload_rejects_non_image():
    response = upload(login("reporter_a"), "notes.txt", b"hello", "text/plain")
    envelope = assert_error(response, 400, "UNSUPPORTED_IMAGE_TYPE")
    assert envelope.module == "evidence_ocr"


def test_upload_exactly_10_mb_is_accepted():
    response = upload(login("reporter_a"), content=png_of_size(MAX_IMAGE_BYTES))
    assert response.status_code == 201, response.text
    assert response.json()["data"]["size_bytes"] == MAX_IMAGE_BYTES


def test_upload_over_10_mb_returns_400():
    response = upload(login("reporter_a"), content=b"\0" * (MAX_IMAGE_BYTES + 1))
    envelope = assert_error(response, 400, "IMAGE_TOO_LARGE")
    assert envelope.error.details == {"max_bytes": MAX_IMAGE_BYTES}


def test_size_check_stops_reading_once_over_10_mb():
    """讀到超過 10 MB 就停：20 MB 的檔案，最多只讀到 10 MB 再多一段。"""
    file = UploadFile(file=io.BytesIO(b"\0" * (2 * MAX_IMAGE_BYTES)), filename="big.png")
    with pytest.raises(ApiError) as error:
        asyncio.run(_read_upload(file))
    assert error.value.code == "IMAGE_TOO_LARGE"
    assert file.file.tell() <= MAX_IMAGE_BYTES + READ_CHUNK_BYTES


@pytest.mark.parametrize("content, content_type, code", [
    (b"just text pretending to be a png", "image/png", "UNSUPPORTED_IMAGE_TYPE"),   # 宣稱是 PNG，開頭卻不是
    (b"\x89PNG\r\n\x1a\n" + b"broken", "image/png", "IMAGE_DECODE_FAILED"),      # 開頭像 PNG，內容是壞的
    (png_bytes(150, 100), "image/png", "IMAGE_TOO_SMALL"),                            # 短邊不到 200 px
])
def test_bad_images_are_rejected_and_not_saved(content, content_type, code, isolated_evidence_dir):
    response = upload(login("reporter_a"), content=content, content_type=content_type)
    assert_error(response, 400, code)
    assert not isolated_evidence_dir.exists() or not any(isolated_evidence_dir.iterdir()), "不合格的檔案不能存"


def test_upload_without_file_returns_400():
    response = login("reporter_a").post(f"/api/v1/cases/{CASE_ID}/evidence/images")
    assert_error(response, 400, "INVALID_REQUEST")


def test_upload_with_invalid_case_id_returns_case_not_found():
    response = upload(login("reporter_a"), case_id="not-a-uuid")
    assert assert_error(response, 404, "CASE_NOT_FOUND").case_id == "not-a-uuid"


# ---------- 辨識 ----------


@pytest.mark.parametrize("account_id", ALLOWED_ACCOUNTS)
def test_ocr_returns_200_with_contract_fields(account_id):
    response = run_ocr(login(account_id))
    assert response.status_code == 200, response.text

    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.module == "evidence_ocr"
    assert envelope.needs_human_review is True
    data = envelope.data
    assert OCR_FIELDS <= data.keys()
    assert data["quality_status"] in {"readable", "needs_recapture", "unrelated"}
    assert data["alarm_code"] == "E23"
    for reading in data["readings"]:
        assert {"name", "value", "unit", "confidence", "bbox"} <= reading.keys()


def test_ocr_without_login_returns_401():
    assert_error(run_ocr(login()), 401, "UNAUTHORIZED")


@pytest.mark.parametrize("account_id", OTHER_ACCOUNTS)
def test_other_roles_cannot_run_ocr(account_id):
    assert_error(run_ocr(login(account_id)), 403, "FORBIDDEN")


# ---------- 查詢、列表 ----------
# 讀取也要先登入（跟 M3、M4、M5 一樣）；證據是不是屬於這個人能看的案件，等接資料庫時再查（組長 10/1 決定）
READ_URLS = (f"/api/v1/evidence/{MOCK_EVIDENCE_ID}", f"/api/v1/cases/{CASE_ID}/evidence")


def test_reading_evidence_requires_login():
    for url in READ_URLS:
        assert_error(client.get(url), 401, "UNAUTHORIZED")


def test_admin_cannot_read_evidence():
    """Demo 管理不能看案件（docs/06 第 3 節），照片也不能看。"""
    for url in READ_URLS:
        assert_error(login("admin").get(url), 403, "FORBIDDEN")


def test_every_role_that_can_see_cases_can_read_evidence():
    for account_id in ("reporter_a", "supervisor_a", "technician_a", "auditor"):
        browser = login(account_id)
        for url in READ_URLS:
            assert browser.get(url).status_code == 200, (account_id, url)


def test_get_evidence_has_metadata_and_ocr_result():
    response = login("reporter_a").get(f"/api/v1/evidence/{MOCK_EVIDENCE_ID}")
    assert response.status_code == 200, response.text
    data = SuccessEnvelope.model_validate(response.json()).data
    assert (
        OCR_FIELDS | {"case_id", "filename", "content_type", "size_bytes"}
        <= data.keys()
    )
    assert (data["filename"], data["size_bytes"]) == (MOCK_FILENAME, MOCK_SIZE_BYTES)


def test_list_case_evidence():
    response = login("supervisor_a").get(f"/api/v1/cases/{CASE_ID}/evidence")
    assert response.status_code == 200, response.text
    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.case_id == CASE_ID
    assert [item["evidence_id"] for item in envelope.data["items"]] == [
        MOCK_EVIDENCE_ID
    ]


def test_unknown_evidence_id_returns_not_found():
    for response in (
        run_ocr(login("reporter_a"), "unknown"),
        login("reporter_a").get("/api/v1/evidence/unknown"),
    ):
        assert_error(response, 404, "EVIDENCE_NOT_FOUND")


def test_list_with_invalid_case_id_returns_case_not_found():
    assert_error(login("reporter_a").get("/api/v1/cases/not-a-uuid/evidence"), 404, "CASE_NOT_FOUND")


# ---------- 人工覆核 ----------


def review(browser, reviewer_id, decision="confirm", corrections=None):
    return browser.patch(
        f"/api/v1/evidence/{MOCK_EVIDENCE_ID}/review",
        json={
            "reviewer_id": reviewer_id,
            "decision": decision,
            "corrections": corrections or {},
            "reason": "對照原圖確認",
        },
    )


def test_supervisor_can_correct_and_model_result_is_kept():
    response = review(
        login("supervisor_a"), "supervisor_a", "correct", {"alarm_code": "E24"}
    )
    assert response.status_code == 200, response.text
    data = SuccessEnvelope.model_validate(response.json()).data
    assert data["review_status"] == "corrected"
    assert data["model_result"]["alarm_code"] == "E23"
    assert data["reviewed_result"]["alarm_code"] == "E24"
    assert data["reviewer_id"] == "supervisor_a"


def test_reporter_can_request_recapture():
    response = review(login("reporter_a"), "reporter_a", "request_recapture")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert (data["review_status"], data["quality_status"]) == (
        "rejected",
        "needs_recapture",
    )


def test_review_without_login_returns_401():
    assert_error(review(login(), "supervisor_a"), 401, "UNAUTHORIZED")


@pytest.mark.parametrize("account_id", OTHER_ACCOUNTS)
def test_other_roles_cannot_review(account_id):
    assert_error(review(login(account_id), account_id), 403, "FORBIDDEN")


def test_cannot_review_as_someone_else():
    assert_error(review(login("supervisor_a"), "supervisor_b"), 403, "ACTOR_MISMATCH")


def test_correct_without_corrections_returns_400():
    assert_error(
        review(login("supervisor_a"), "supervisor_a", "correct"),
        400,
        "CORRECTIONS_REQUIRED",
    )


def test_invalid_decision_returns_400():
    assert_error(
        review(login("supervisor_a"), "supervisor_a", "approve"), 400, "INVALID_REQUEST"
    )


def without_nulls(value):
    """FastAPI 產生規格檔時會省略值是 null 的 key（list 裡的不動），這裡照樣拿掉再比。"""
    if isinstance(value, dict):
        return {key: without_nulls(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [without_nulls(item) for item in value]
    return value


def test_openapi_example_shows_the_full_ocr_format():
    """規格檔（/docs）上的辨識範例要有完整欄位，而且通過同一套格式規則（組長 10/5：OpenAPI 跟著更新）。"""
    from app.modules.evidence_ocr.router import OCR_RESPONSE_EXAMPLE
    spec = json.loads((ROOT / "docs" / "openapi.json").read_text(encoding="utf-8"))
    example = spec["paths"]["/api/v1/evidence/{evidence_id}/ocr"]["post"]["responses"]["200"]["content"][
        "application/json"]["example"]
    assert example == without_nulls(OCR_RESPONSE_EXAMPLE), "規格檔過期了：執行 python -m app.common.openapi"
    assert "tesseract_text 為 null" in spec["paths"]["/api/v1/evidence/{evidence_id}/ocr"]["post"]["responses"][
        "200"]["description"], "被省略的 null 欄位要在說明裡寫出來"
    example = OCR_RESPONSE_EXAMPLE                # 格式規則用完整的範例（含 null 欄位）檢查
    assert_ocr_data(example["data"], 640, 360)
    SuccessEnvelope.model_validate(example)
