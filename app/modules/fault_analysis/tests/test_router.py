"""M3 POST /api/v1/cases/{case_id}/fault-analyses 的假資料版本測試。"""

from fastapi.testclient import TestClient

from app.common.schemas import ErrorEnvelope, SuccessEnvelope
from app.main import app

client = TestClient(app)

CASE_ID = "11111111-1111-4111-8111-111111111111"
REQUEST = {
    "telemetry_dataset_id": "lbnl-rtu-experimental-v1",
    "telemetry_window_id": "exp_case_001_window_01",
    "observations": [],
    "source_evidence_ids": [],
}
LABELS = {"normal", "oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias"}


def test_create_fault_analysis_returns_201_with_contract_fields():
    response = client.post(f"/api/v1/cases/{CASE_ID}/fault-analyses", json=REQUEST)
    assert response.status_code == 201, response.text

    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.case_id == CASE_ID
    assert envelope.module == "rtu_fault_analysis"

    data = envelope.data
    assert data["telemetry_window_id"] == REQUEST["telemetry_window_id"]
    assert data["label"] in LABELS
    assert set(data["class_probabilities"]) == LABELS
    assert abs(sum(data["class_probabilities"].values()) - 1.0) < 1e-9
    assert data["data_quality"]["status"] == "pass"

    evidence = response.json()["evidence"]
    assert len(evidence) >= 3, "頁面要顯示三項以上主要證據（docs/03 第 7 節）"
    for item in evidence:
        assert item["type"] == "model_feature"
        assert {"feature", "direction", "importance", "summary"} <= item.keys()


def test_invalid_case_id_returns_case_not_found():
    response = client.post("/api/v1/cases/not-a-uuid/fault-analyses", json=REQUEST)
    assert response.status_code == 404, response.text

    envelope = ErrorEnvelope.model_validate(response.json())
    assert envelope.module == "rtu_fault_analysis"
    assert envelope.case_id == "not-a-uuid"
    assert envelope.error.code == "CASE_NOT_FOUND"


FAULT_ANALYSIS_ID = "00000000-0000-0000-0000-000000000000"
REVIEW_REQUEST = {
    "review_label": "incorrect_economizer_setpoint",
    "review_note": "現場確認是設定值錯誤",
    "actor_id": "supervisor_a",
}


def as_supervisor():
    """覆核只有登入的主管可以做（docs/06 第 3 節）；沒登入、不是主管、冒用別人的測試在 tests/contract/test_review_permissions.py。"""
    browser = TestClient(app)
    assert browser.post("/api/v1/demo/session", json={"account_id": "supervisor_a"}).status_code == 200
    return browser


def test_get_latest_fault_analysis():
    response = client.get(f"/api/v1/cases/{CASE_ID}/fault-analyses/latest")
    assert response.status_code == 200, response.text

    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.case_id == CASE_ID
    assert envelope.data["fault_analysis_id"] == FAULT_ANALYSIS_ID


def test_get_latest_with_invalid_case_id_returns_case_not_found():
    response = client.get("/api/v1/cases/not-a-uuid/fault-analyses/latest")
    assert response.status_code == 404
    assert ErrorEnvelope.model_validate(response.json()).error.code == "CASE_NOT_FOUND"


def test_get_fault_analysis_by_id():
    response = client.get(f"/api/v1/fault-analyses/{FAULT_ANALYSIS_ID}")
    assert response.status_code == 200, response.text

    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.module == "rtu_fault_analysis"
    assert envelope.data["fault_analysis_id"] == FAULT_ANALYSIS_ID


def test_get_unknown_fault_analysis_returns_404():
    response = client.get("/api/v1/fault-analyses/does-not-exist")
    assert response.status_code == 404

    envelope = ErrorEnvelope.model_validate(response.json())
    assert envelope.module == "rtu_fault_analysis"
    assert envelope.error.code == "FAULT_ANALYSIS_NOT_FOUND"


def test_create_review_keeps_model_label_and_review_label():
    response = as_supervisor().post(f"/api/v1/fault-analyses/{FAULT_ANALYSIS_ID}/reviews", json=REVIEW_REQUEST)
    assert response.status_code == 200, response.text

    data = SuccessEnvelope.model_validate(response.json()).data
    assert data["model_label"] == "oa_damper_stuck", "覆核不可以覆寫模型原判"
    assert data["review_label"] == REVIEW_REQUEST["review_label"]
    assert data["actor_id"] == REVIEW_REQUEST["actor_id"]


def test_create_review_rejects_unknown_label():
    body = {**REVIEW_REQUEST, "review_label": "compressor_failure"}
    response = as_supervisor().post(f"/api/v1/fault-analyses/{FAULT_ANALYSIS_ID}/reviews", json=body)
    assert response.status_code == 400

    envelope = ErrorEnvelope.model_validate(response.json())
    fields = {item["field"] for item in envelope.error.details["fields"]}
    assert "body.review_label" in fields


def test_create_review_for_unknown_fault_analysis_returns_404():
    response = as_supervisor().post("/api/v1/fault-analyses/does-not-exist/reviews", json=REVIEW_REQUEST)
    assert response.status_code == 404
    assert ErrorEnvelope.model_validate(response.json()).error.code == "FAULT_ANALYSIS_NOT_FOUND"
