"""
M5 工單流程｜第 1 步測試：假資料版 API

確認 docs/05 第 5.2～5.6 節的 8 個網址都做出來了，而且：
- 一律回共同格式（SuccessEnvelope／ErrorEnvelope）
- 狀態碼照 docs/06 第 5.2 節：第一次建立工單草稿回 201，其他動作和查詢回 200
- 缺必填欄位、或填了不存在的選項，回 400
- 主程式（main.py）已經接上 M5

在本機執行（在 rtu-maintenance-platform 資料夾裡）：
    pytest app/modules/work_order -v
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common.errors import register_error_handlers
from app.common.schemas import ErrorEnvelope, SuccessEnvelope
from app.modules.work_order.router import router

# 用一個只掛 M5 的小 app 來測：其他模組就算壞了，也不影響 M5 的測試。
# 主程式有沒有接上 M5，由最後一個測試檢查。
m5_app = FastAPI()
register_error_handlers(m5_app)
m5_app.include_router(router)
client = TestClient(m5_app)

CASE_ID = "11111111-1111-4111-8111-111111111111"
WORK_ORDER_ID = "22222222-2222-4222-8222-222222222222"

# docs/05 第 5.2 節的請求範例
SUGGESTION_REQUEST = {
    "intake_id": "33333333-3333-4333-8333-333333333333",
    "evidence_ids": ["44444444-4444-4444-8444-444444444444"],
    "fault_analysis_id": "55555555-5555-4555-8555-555555555555",
    "knowledge_answer_id": "66666666-6666-4666-8666-666666666666",
}

# docs/05 第 5.3 節的請求範例
DRAFT_REQUEST = {
    "decision_suggestion_id": "77777777-7777-4777-8777-777777777777",
    "title": "檢查 RTU 外氣風門作動",
    "priority": "high",
    "description": "依案件證據建立的待核准草稿",
    "recommended_actions": ["確認命令與回授", "檢查致動器連結與機械阻塞"],
    "safety_notes": ["依現場 SOP 隔離設備後再檢查"],
    "evidence_refs": [
        {"type": "record", "record_type": "fault_analysis",
         "id": "55555555-5555-4555-8555-555555555555", "version": "rtu-fault-v1.0.0"},
    ],
}


def test_all_contract_endpoints_exist():
    """docs/05 第 5.2～5.6 節的 8 個網址都要在，路徑參數的名稱也要一字不差。"""
    expected = {
        ("POST", "/api/v1/cases/{case_id}/decision-suggestions"),
        ("POST", "/api/v1/cases/{case_id}/work-order-drafts"),
        ("PATCH", "/api/v1/work-orders/{work_order_id}/draft"),
        ("POST", "/api/v1/work-orders/{work_order_id}/actions"),
        ("GET", "/api/v1/cases/{case_id}/work-orders"),
        ("GET", "/api/v1/work-orders/{work_order_id}"),
        ("GET", "/api/v1/work-orders/{work_order_id}/audit-events"),
        ("GET", "/api/v1/work-orders"),
    }
    existing = {(method, route.path) for route in router.routes for method in route.methods}
    assert expected <= existing, f"還缺這些網址：{sorted(expected - existing)}"


def test_decision_suggestion_always_needs_human_review():
    """決策建議：唯讀、回 200；不論信心多高，都要人工確認（docs/05 第 5.2 節）。"""
    response = client.post(f"/api/v1/cases/{CASE_ID}/decision-suggestions", json=SUGGESTION_REQUEST)
    assert response.status_code == 200, response.text

    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.case_id == CASE_ID, "回傳的 case_id 必須等於網址裡的 case_id"
    assert envelope.module == "work_order_decision"
    assert envelope.needs_human_review is True
    assert envelope.data["suggested_priority"] in {"low", "medium", "high", "critical"}


def test_first_draft_returns_201_and_waits_for_supervisor():
    """第一次建立工單草稿回 201；草稿只是在等主管核准，不是已經核准（docs/05 第 5.3 節）。"""
    response = client.post(f"/api/v1/cases/{CASE_ID}/work-order-drafts", json=DRAFT_REQUEST)
    assert response.status_code == 201, response.text

    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.case_id == CASE_ID
    assert envelope.data["case_state"] == "PENDING_SUPERVISOR_APPROVAL"
    assert envelope.data["version"] == 1
    assert envelope.data["work_order_id"] and envelope.data["created_by"]
    # 證據引用要原樣保留，包括 record_type、version 這些模組自己加的欄位
    evidence = response.json()["evidence"][0]
    assert (evidence["record_type"], evidence["version"]) == ("fault_analysis", "rtu-fault-v1.0.0")


def test_draft_without_title_returns_400():
    """缺必填欄位（title）要回 400 ErrorEnvelope。"""
    request = {key: value for key, value in DRAFT_REQUEST.items() if key != "title"}
    response = client.post(f"/api/v1/cases/{CASE_ID}/work-order-drafts", json=request)
    assert response.status_code == 400, response.text
    assert ErrorEnvelope.model_validate(response.json()).error.code == "INVALID_REQUEST"


def test_draft_with_unknown_priority_returns_400():
    """優先級只有 low／medium／high／critical 四種，填別的回 400。"""
    response = client.post(f"/api/v1/cases/{CASE_ID}/work-order-drafts", json={**DRAFT_REQUEST, "priority": "urgent"})
    assert response.status_code == 400, response.text


def test_supervisor_edit_bumps_version_but_does_not_approve():
    """主管修改草稿：版本加一，但狀態還是等待核准（docs/05 第 5.4 節）。"""
    request = {"expected_version": 1, "title": "檢查 RTU 外氣風門作動與回授", "edit_reason": "補充檢查範圍"}
    response = client.patch(f"/api/v1/work-orders/{WORK_ORDER_ID}/draft", json=request)
    assert response.status_code == 200, response.text

    data = SuccessEnvelope.model_validate(response.json()).data
    assert data["version"] == 2
    assert data["case_state"] == "PENDING_SUPERVISOR_APPROVAL"


# docs/05 第 4.2 節的表：動作、前一個狀態、下一個狀態
TRANSITION_TABLE = [
    ("request_more_information", "PENDING_SUPERVISOR_APPROVAL", "NEEDS_INFORMATION"),
    ("approve", "PENDING_SUPERVISOR_APPROVAL", "APPROVED"),
    ("reject", "PENDING_SUPERVISOR_APPROVAL", "REJECTED"),
    ("assign", "APPROVED", "ASSIGNED"),
    ("start_work", "ASSIGNED", "IN_PROGRESS"),
    ("submit_for_verification", "IN_PROGRESS", "PENDING_VERIFICATION"),
    ("verify_and_close", "PENDING_VERIFICATION", "CLOSED"),
    ("return_to_work", "PENDING_VERIFICATION", "IN_PROGRESS"),
]


@pytest.mark.parametrize("action,previous_state,next_state", TRANSITION_TABLE, ids=[row[0] for row in TRANSITION_TABLE])
def test_action_reports_state_change(action, previous_state, next_state):
    """每個動作都回 200，並回報前後狀態、加一後的版本和稽核紀錄 ID（docs/05 第 5.5 節）。"""
    request = {"action": action, "expected_version": 3, "note": "測試", "assignee_id": "technician_a"}
    response = client.post(f"/api/v1/work-orders/{WORK_ORDER_ID}/actions", json=request)
    assert response.status_code == 200, response.text

    envelope = SuccessEnvelope.model_validate(response.json())
    # envelope 的 status 是「這次呼叫成功」，跟案件流程狀態 case_state 是兩回事
    assert envelope.status == "success"
    assert envelope.data["previous_case_state"] == previous_state
    assert envelope.data["case_state"] == next_state
    assert envelope.data["version"] == 4
    assert envelope.data["audit_event_id"] and envelope.data["performed_by"]


def test_unknown_action_returns_400():
    """表上沒有的動作（例如想讓 AI 自己結案的 auto_close）回 400。表上有、但目前狀態不能做的，第 2 步回 409。"""
    response = client.post(f"/api/v1/work-orders/{WORK_ORDER_ID}/actions", json={"action": "auto_close", "expected_version": 3})
    assert response.status_code == 400, response.text
    assert ErrorEnvelope.model_validate(response.json()).error.code == "INVALID_REQUEST"


@pytest.mark.parametrize(
    "url",
    [
        f"/api/v1/cases/{CASE_ID}/work-orders",
        f"/api/v1/work-orders/{WORK_ORDER_ID}",
        f"/api/v1/work-orders/{WORK_ORDER_ID}/audit-events",
        "/api/v1/work-orders?case_state=PENDING_SUPERVISOR_APPROVAL",
    ],
    ids=["case-work-orders", "work-order", "audit-events", "supervisor-queue"],
)
def test_queries_return_200_envelope(url):
    """4 個查詢都回 200 和共同格式（docs/05 第 5.6 節）。"""
    response = client.get(url)
    assert response.status_code == 200, response.text
    assert SuccessEnvelope.model_validate(response.json()).module == "work_order_decision"


def test_supervisor_queue_filters_by_case_state():
    """主管的待核准佇列用 case_state 篩選；跨案件的清單，case_id 是 null（docs/06 第 5.2 節）。"""
    pending = client.get("/api/v1/work-orders", params={"case_state": "PENDING_SUPERVISOR_APPROVAL"}).json()
    closed = client.get("/api/v1/work-orders", params={"case_state": "CLOSED"}).json()

    assert pending["case_id"] is None
    assert [order["case_state"] for order in pending["data"]["work_orders"]] == ["PENDING_SUPERVISOR_APPROVAL"]
    assert closed["data"]["work_orders"] == []


def test_unknown_case_state_returns_400():
    """不存在的狀態名稱回 400。"""
    response = client.get("/api/v1/work-orders", params={"case_state": "DONE"})
    assert response.status_code == 400, response.text


def test_audit_event_has_contract_fields():
    """稽核紀錄至少要有這些欄位（docs/05 第 5.6 節）。"""
    response = client.get(f"/api/v1/work-orders/{WORK_ORDER_ID}/audit-events")
    event = response.json()["data"]["audit_events"][0]
    required = {
        "before", "after", "actor_id", "role", "action", "timestamp",
        "request_id", "correlation_id", "evidence_versions", "model_version", "index_version",
        "fallback_used", "previous_hash", "event_hash",
    }
    assert required <= event.keys(), f"稽核紀錄缺少：{sorted(required - event.keys())}"


def test_m5_is_mounted_on_main_app():
    """組長把 M5 接上 main.py 之後，主程式也找得到 M5 的網址，不會回 404。"""
    from app.main import app  # 只有這個測試需要主程式

    response = TestClient(app).get("/api/v1/work-orders")
    assert response.status_code == 200, f"主程式找不到 M5 的網址（回了 {response.status_code}），main.py 還沒接上 M5"
