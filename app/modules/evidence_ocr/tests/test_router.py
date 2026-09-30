"""
M2 五個端點（docs/02 第 5.1 節）的假資料版本測試。

M2 的 router 由組長接進 app/main.py（docs/06 第 2.1 節），還沒接上之前，
這裡自己組一個小 app：掛上共用錯誤格式、Demo 登入和 M2 的 router。

不需要資料庫。
    pytest app/modules/evidence_ocr/tests -q
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common.auth import install_demo_login
from app.common.auth import router as demo_login_router
from app.common.errors import register_error_handlers
from app.common.schemas import ErrorEnvelope, SuccessEnvelope
from app.modules.evidence_ocr.router import MOCK_EVIDENCE_ID, router

ROOT = Path(__file__).resolve().parents[4]
GOLDEN_IMAGE = (
    ROOT / "fixtures" / "golden_case_001" / "inputs" / "m2_panel_alarm_E07.png"
)

CASE_ID = "11111111-1111-4111-8111-111111111111"
OCR_FIELDS = {
    "evidence_id",
    "sha256",
    "quality_status",
    "quality_issues",
    "screen_region",
    "raw_text",
    "normalized_text",
    "alarm_code",
    "readings",
    "field_confidence",
    "review_status",
}


def make_app() -> FastAPI:
    demo = FastAPI()
    register_error_handlers(demo)
    install_demo_login(demo)
    demo.include_router(demo_login_router)
    demo.include_router(router)
    return demo


app = make_app()
client = TestClient(app)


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


# ---------- 上傳 ----------


def test_upload_image_returns_201_with_file_info():
    content = GOLDEN_IMAGE.read_bytes()
    response = client.post(
        f"/api/v1/cases/{CASE_ID}/evidence/images",
        files={"file": (GOLDEN_IMAGE.name, content, "image/png")},
    )
    assert response.status_code == 201, response.text

    envelope = SuccessEnvelope.model_validate(response.json())
    assert (envelope.case_id, envelope.module) == (CASE_ID, "evidence_ocr")
    data = envelope.data
    assert data["evidence_id"] == MOCK_EVIDENCE_ID
    assert (data["filename"], data["content_type"], data["size_bytes"]) == (
        GOLDEN_IMAGE.name,
        "image/png",
        len(content),
    )
    assert data["review_status"] == "unreviewed"
    assert response.json()["evidence"][0] == {
        "type": "image",
        "id": MOCK_EVIDENCE_ID,
        "sha256": data["sha256"],
        "locator": None,
        "score": None,
    }


def test_upload_rejects_non_image():
    response = client.post(
        f"/api/v1/cases/{CASE_ID}/evidence/images",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    envelope = assert_error(response, 400, "UNSUPPORTED_IMAGE_TYPE")
    assert envelope.module == "evidence_ocr"


def test_upload_without_file_returns_400():
    response = client.post(f"/api/v1/cases/{CASE_ID}/evidence/images")
    assert_error(response, 400, "INVALID_REQUEST")


def test_upload_with_invalid_case_id_returns_case_not_found():
    response = client.post(
        "/api/v1/cases/not-a-uuid/evidence/images",
        files={"file": ("a.png", b"x", "image/png")},
    )
    assert assert_error(response, 404, "CASE_NOT_FOUND").case_id == "not-a-uuid"


# ---------- OCR、查詢、列表 ----------


def test_ocr_returns_200_with_contract_fields():
    response = client.post(f"/api/v1/evidence/{MOCK_EVIDENCE_ID}/ocr")
    assert response.status_code == 200, response.text

    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.module == "evidence_ocr"
    assert envelope.needs_human_review is True
    data = envelope.data
    assert OCR_FIELDS <= data.keys()
    assert data["quality_status"] in {"readable", "needs_recapture", "unrelated"}
    assert data["alarm_code"] == "E07"
    for reading in data["readings"]:
        assert {"name", "value", "unit", "confidence", "bbox"} <= reading.keys()


def test_get_evidence_has_metadata_and_ocr_result():
    response = client.get(f"/api/v1/evidence/{MOCK_EVIDENCE_ID}")
    assert response.status_code == 200, response.text
    data = SuccessEnvelope.model_validate(response.json()).data
    assert (
        OCR_FIELDS | {"case_id", "filename", "content_type", "size_bytes"}
        <= data.keys()
    )


def test_list_case_evidence():
    response = client.get(f"/api/v1/cases/{CASE_ID}/evidence")
    assert response.status_code == 200, response.text
    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.case_id == CASE_ID
    assert [item["evidence_id"] for item in envelope.data["items"]] == [
        MOCK_EVIDENCE_ID
    ]


def test_unknown_evidence_id_returns_not_found():
    for response in (
        client.post("/api/v1/evidence/unknown/ocr"),
        client.get("/api/v1/evidence/unknown"),
    ):
        assert_error(response, 404, "EVIDENCE_NOT_FOUND")


def test_list_with_invalid_case_id_returns_case_not_found():
    assert_error(client.get("/api/v1/cases/not-a-uuid/evidence"), 404, "CASE_NOT_FOUND")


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
        login("supervisor_a"), "supervisor_a", "correct", {"alarm_code": "E08"}
    )
    assert response.status_code == 200, response.text
    data = SuccessEnvelope.model_validate(response.json()).data
    assert data["review_status"] == "corrected"
    assert data["model_result"]["alarm_code"] == "E07"
    assert data["reviewed_result"]["alarm_code"] == "E08"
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


def test_other_roles_cannot_review():
    for account_id in ("technician_a", "auditor", "admin"):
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
