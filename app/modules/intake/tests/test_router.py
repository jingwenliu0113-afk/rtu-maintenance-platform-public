"""
M1 七個端點（docs/01 第 5.1 節）的假資料版本測試。

M1 的 router 由組長接進 app/main.py（docs/06 第 2.1 節），還沒接上之前，
這裡自己組一個小 app：掛上共用錯誤格式、Demo 登入和 M1 的 router。

不需要資料庫。
    pytest app/modules/intake/tests -q
"""

from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common.auth import install_demo_login
from app.common.auth import router as demo_login_router
from app.common.errors import register_error_handlers
from app.common.schemas import ErrorEnvelope, SuccessEnvelope
from app.modules.intake.router import MOCK_CASE_CODE, router


def make_app() -> FastAPI:
    demo = FastAPI()
    register_error_handlers(demo)
    install_demo_login(demo)
    demo.include_router(demo_login_router)
    demo.include_router(router)
    return demo


app = make_app()

CASE_ID = "11111111-1111-4111-8111-111111111111"
# docs/01 第 4.2 節的必要業務欄位
FIELDS = {
    "site_code", "asset_id", "asset_description", "symptom_summary", "observed_at",
    "observed_at_unknown", "impact_level", "safety_concern", "evidence_ids", "reporter_id",
}
# docs/01 第 5.3 節 data 裡一定要有的東西
DRAFT_KEYS = {
    "intake_id", "intake_status", "schema_version", "fields", "missing_fields", "conflicts",
    "next_question", "field_confidence", "field_sources",
}
# docs/01 第 5.2 節的範例訊息；reporter_id 要跟登入的 Demo 帳號一樣
MESSAGE = {
    "schema_version": "1.0",
    "message_id": "msg-0001",
    "reporter_id": "reporter_a",
    "text": "桃園一廠三樓的 RTU-03 從今天早上開始送風不冷，辦公區已經很悶，沒有聞到燒焦味。",
    "sent_at": "2026-09-21T09:10:00+08:00",
    "channel": "internal_web",
}


def login(account_id: str | None = None) -> TestClient:
    """開一個瀏覽器；有給帳號就先登入那個 Demo 帳號。"""
    browser = TestClient(app)
    if account_id:
        assert browser.post("/api/v1/demo/session", json={"account_id": account_id}).status_code == 200
    return browser


def line_event(text: str, event_id: str = "01JTESTEVENT0000000000001") -> dict:
    """一個 LINE 文字訊息事件（LINE Messaging API 的 webhook 格式）。"""
    return {
        "destination": "Uxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "events": [{
            "type": "message",
            "webhookEventId": event_id,
            "timestamp": 1758417000000,
            "mode": "active",
            "source": {"type": "user", "userId": "U4af4980629aaaaaaaaaaaaaaaaaaaaaaa"},
            "replyToken": "nHuyWiB7yP5Zw52FIkcQobQuGDXCTA",
            "message": {"id": "468789577898262530", "type": "text", "text": text},
        }],
    }


def assert_draft(envelope: SuccessEnvelope, case_id: str = CASE_ID) -> dict:
    assert envelope.case_id == case_id
    assert envelope.module == "intake"
    assert envelope.needs_human_review is True, "送主管審核前一律要人看（docs/01 第 5.3 節）"
    assert envelope.model_version
    data = envelope.data
    assert DRAFT_KEYS <= data.keys()
    assert set(data["fields"]) == FIELDS
    assert data["fields"]["impact_level"] in {"none", "low", "medium", "high", "unknown"}
    # 有值的欄位都要能回指原訊息（docs/01 第 5.3 節）
    for field, value in data["fields"].items():
        if field in {"reporter_id", "evidence_ids", "observed_at_unknown"} or value is None:
            continue
        if field in data.get("manual_overrides", {}):
            continue
        assert data["field_sources"].get(field), f"{field} 有值但沒有原文出處"
    return data


# --------------------------------------------------------------------------
# POST /api/v1/cases
# --------------------------------------------------------------------------

def test_create_case_returns_201_with_new_ids():
    browser = login("reporter_a")
    first = browser.post("/api/v1/cases")
    second = browser.post("/api/v1/cases")
    assert first.status_code == 201, first.text

    envelope = SuccessEnvelope.model_validate(first.json())
    data = envelope.data
    assert envelope.case_id == data["case_id"]
    assert UUID(data["case_id"]).version == 4
    assert UUID(data["intake_id"]).version == 4
    assert data["case_state"] == "INTAKE_DRAFT"
    assert data["reporter_id"] == "reporter_a", "reporter_id 取自登入身分"
    assert data["intake_page"] == f"/demo/intake?case_code={data['case_code']}"
    # 每建一次都是新的案件（docs/01 第 12 節第 3 點）
    assert second.json()["data"]["case_id"] != data["case_id"]
    assert second.json()["data"]["intake_id"] != data["intake_id"]


def test_create_case_requires_login():
    response = login().post("/api/v1/cases")
    assert response.status_code == 401
    assert ErrorEnvelope.model_validate(response.json()).error.code == "UNAUTHORIZED"


@pytest.mark.parametrize("account_id", ["supervisor_a", "technician_a", "auditor", "admin"])
def test_only_reporter_can_create_case(account_id):
    response = login(account_id).post("/api/v1/cases")
    assert response.status_code == 403
    envelope = ErrorEnvelope.model_validate(response.json())
    assert (envelope.module, envelope.error.code) == ("intake", "FORBIDDEN")


# --------------------------------------------------------------------------
# POST /api/v1/cases/{case_id}/intake/messages
# --------------------------------------------------------------------------

def test_post_message_returns_draft():
    response = login("reporter_a").post(f"/api/v1/cases/{CASE_ID}/intake/messages", json=MESSAGE)
    assert response.status_code == 200, response.text

    envelope = SuccessEnvelope.model_validate(response.json())
    data = assert_draft(envelope)
    assert envelope.status == "needs_review"
    assert data["fields"]["reporter_id"] == "reporter_a"
    assert data["field_sources"]["asset_id"] == [{"message_id": "msg-0001", "quote": "RTU-03"}]
    assert {"type": "message", "id": "msg-0001"} in [e.model_dump(exclude_none=True) for e in envelope.evidence]


def test_post_message_rejects_other_reporter_id():
    response = login("reporter_a").post(f"/api/v1/cases/{CASE_ID}/intake/messages",
                                        json={**MESSAGE, "reporter_id": "reporter_b"})
    assert response.status_code == 403
    assert ErrorEnvelope.model_validate(response.json()).error.code == "ACTOR_MISMATCH"


def test_post_message_missing_text_returns_400_without_echoing_input():
    secret = "不應該出現在錯誤回應裡的報修內容"
    body = {key: value for key, value in MESSAGE.items() if key != "text"}
    response = login("reporter_a").post(f"/api/v1/cases/{CASE_ID}/intake/messages", json={**body, "note": secret})
    assert response.status_code == 400, response.text
    envelope = ErrorEnvelope.model_validate(response.json())
    assert envelope.error.code == "INVALID_REQUEST"
    assert "body.text" in {item["field"] for item in envelope.error.details["fields"]}
    assert secret not in response.text


def test_post_message_from_line_channel_is_rejected():
    """LINE 不收故障描述（docs/01 第 3 節第 8 點），內部報修頁以外的 channel 一律 400。"""
    response = login("reporter_a").post(f"/api/v1/cases/{CASE_ID}/intake/messages",
                                        json={**MESSAGE, "channel": "line"})
    assert response.status_code == 400


def test_post_message_with_invalid_case_id_returns_case_not_found():
    response = login("reporter_a").post("/api/v1/cases/not-a-uuid/intake/messages", json=MESSAGE)
    assert response.status_code == 404
    envelope = ErrorEnvelope.model_validate(response.json())
    assert (envelope.module, envelope.case_id, envelope.error.code) == ("intake", "not-a-uuid", "CASE_NOT_FOUND")


# --------------------------------------------------------------------------
# GET / PATCH /api/v1/cases/{case_id}/intake
# --------------------------------------------------------------------------

@pytest.mark.parametrize("account_id", ["reporter_a", "supervisor_a", "auditor"])
def test_get_intake(account_id):
    response = login(account_id).get(f"/api/v1/cases/{CASE_ID}/intake")
    assert response.status_code == 200, response.text
    assert_draft(SuccessEnvelope.model_validate(response.json()))


def test_technician_cannot_view_intake():
    assert login("technician_a").get(f"/api/v1/cases/{CASE_ID}/intake").status_code == 403


def test_patch_intake_keeps_original_and_records_override():
    response = login("supervisor_a").patch(f"/api/v1/cases/{CASE_ID}/intake",
                                           json={"fields": {"impact_level": "high"}, "note": "現場確認已影響產線"})
    assert response.status_code == 200, response.text

    data = assert_draft(SuccessEnvelope.model_validate(response.json()))
    assert data["fields"]["impact_level"] == "high"
    assert data["manual_overrides"]["impact_level"] == {
        "value": "high", "previous_value": "medium", "actor_id": "supervisor_a", "role": "supervisor",
    }
    # 原本抽到的出處留著，不被人工值蓋掉
    assert data["field_sources"]["impact_level"]


def test_patch_intake_can_set_field_to_unknown():
    """safety_concern 改成 null（不確定）是合法的修改，不能被當成「沒送」。"""
    response = login("reporter_a").patch(f"/api/v1/cases/{CASE_ID}/intake",
                                         json={"fields": {"safety_concern": None}})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["fields"]["safety_concern"] is None
    assert data["manual_overrides"]["safety_concern"]["previous_value"] is False


@pytest.mark.parametrize("fields", [
    {"impact_level": "critical"},       # 不在固定枚舉裡
    {"reporter_id": "reporter_b"},      # 身分不能改
    {"made_up_field": "x"},             # 契約沒有的欄位
])
def test_patch_intake_rejects_invalid_fields(fields):
    response = login("reporter_a").patch(f"/api/v1/cases/{CASE_ID}/intake", json={"fields": fields})
    assert response.status_code == 400, response.text


def test_patch_intake_without_changes_returns_400():
    response = login("reporter_a").patch(f"/api/v1/cases/{CASE_ID}/intake", json={"fields": {}})
    assert response.status_code == 400
    assert ErrorEnvelope.model_validate(response.json()).error.code == "INTAKE_NO_CHANGES"


@pytest.mark.parametrize("account_id", ["technician_a", "auditor"])
def test_patch_intake_forbidden_roles(account_id):
    response = login(account_id).patch(f"/api/v1/cases/{CASE_ID}/intake", json={"fields": {"impact_level": "low"}})
    assert response.status_code == 403


# --------------------------------------------------------------------------
# POST /api/v1/cases/{case_id}/intake/submit
# --------------------------------------------------------------------------

def test_submit_intake():
    response = login("reporter_a").post(f"/api/v1/cases/{CASE_ID}/intake/submit", json={"confirmed": True},
                                        headers={"Idempotency-Key": "submit-0001"})
    assert response.status_code == 200, response.text
    data = assert_draft(SuccessEnvelope.model_validate(response.json()))
    assert (data["intake_status"], data["case_state"]) == ("submitted", "PENDING_ANALYSIS")


def test_submit_requires_confirmation():
    """使用者沒在頁面上確認草稿，不能送出（docs/01 第 4.3 節最後一項）。"""
    browser = login("reporter_a")
    assert browser.post(f"/api/v1/cases/{CASE_ID}/intake/submit", json={"confirmed": False}).status_code == 400
    assert browser.post(f"/api/v1/cases/{CASE_ID}/intake/submit", json={}).status_code == 400


def test_supervisor_cannot_submit_for_reporter():
    response = login("supervisor_a").post(f"/api/v1/cases/{CASE_ID}/intake/submit", json={"confirmed": True})
    assert response.status_code == 403


# --------------------------------------------------------------------------
# LINE：真實 webhook 和本機模擬器
# --------------------------------------------------------------------------

def test_simulator_start_returns_case_code_and_internal_link_only():
    response = login().post("/api/v1/integrations/line-simulator/events", json=line_event("開始報修"))
    assert response.status_code == 200, response.text

    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.module == "intake"
    result = envelope.data["results"][0]
    assert result["event_id"] == "01JTESTEVENT0000000000001"
    reply = result["replies"][0]["text"]
    assert MOCK_CASE_CODE in reply
    assert f"/demo/intake?case_code={MOCK_CASE_CODE}" in reply
    # LINE 上不能出現設備、地點細節，也不能把 LINE 使用者識別值帶回來（docs/01 第 5.5 節）
    for forbidden in ("RTU-", "TY-PLANT", "送風不冷", "U4af4980629"):
        assert forbidden not in response.text


def test_simulator_status_query():
    reply = login().post("/api/v1/integrations/line-simulator/events",
                         json=line_event(f"查詢 {MOCK_CASE_CODE}")).json()["data"]["results"][0]["replies"][0]["text"]
    assert MOCK_CASE_CODE in reply and "狀態" in reply


def test_simulator_does_not_accept_fault_description():
    """在 LINE 上描述故障，只回說明，請他到內部頁面填（docs/01 第 3 節第 8 點）。"""
    text = "三樓 RTU-03 送風不冷"
    response = login().post("/api/v1/integrations/line-simulator/events", json=line_event(text))
    reply = response.json()["data"]["results"][0]["replies"][0]["text"]
    assert "內部報修頁" in reply
    assert text not in response.text


def test_simulator_and_webhook_give_the_same_replies():
    """兩邊走同一套處理（docs/06 第 7 節），同一個事件回一樣的內容。"""
    body = line_event("開始報修")
    simulated = login().post("/api/v1/integrations/line-simulator/events", json=body).json()["data"]
    real = login().post("/api/v1/integrations/line/webhook", json=body,
                        headers={"X-Line-Signature": "mock-signature"}).json()["data"]
    assert simulated["results"] == real["results"]
    assert (simulated["channel"], real["channel"]) == ("line_simulator", "line")


def test_webhook_without_signature_is_rejected():
    response = login().post("/api/v1/integrations/line/webhook", json=line_event("開始報修"))
    assert response.status_code == 401
    assert ErrorEnvelope.model_validate(response.json()).error.code == "LINE_SIGNATURE_INVALID"


def test_webhook_with_bad_body_returns_400():
    response = login().post("/api/v1/integrations/line/webhook", content=b"not json",
                            headers={"X-Line-Signature": "mock-signature", "Content-Type": "application/json"})
    assert response.status_code == 400
    assert ErrorEnvelope.model_validate(response.json()).error.code == "LINE_EVENT_INVALID"


def test_webhook_verify_request_with_no_events():
    """LINE 後台按「Verify」會送一個沒有事件的請求，要回 200。"""
    response = login().post("/api/v1/integrations/line/webhook", json={"destination": "U1", "events": []},
                            headers={"X-Line-Signature": "mock-signature"})
    assert response.status_code == 200
    assert response.json()["data"]["received_events"] == 0
