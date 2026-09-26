"""
M4 維修知識查證｜API 測試

第 1 步：4 個網址都在、一律回共同格式、輸入不合格回 400、重建索引只有 Demo 管理可以用。

不需要資料庫和模型。在本機執行（在 rtu-maintenance-platform 資料夾裡）：
    pytest app/modules/knowledge -q
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common.auth import DEMO_ACCOUNTS, current_actor, install_demo_login
from app.common.errors import register_error_handlers
from app.common.schemas import ErrorEnvelope, SuccessEnvelope
from app.modules.knowledge.router import router

# 用一個只掛 M4 的小 app 來測：其他模組就算壞了，也不影響 M4 的測試。
m4_app = FastAPI()
register_error_handlers(m4_app)
install_demo_login(m4_app)
m4_app.include_router(router)
client = TestClient(m4_app)

CASE_ID = "11111111-1111-4111-8111-111111111111"
ANSWER_ID = "22222222-2222-4222-8222-222222222222"
QUERY_URL = f"/api/v1/cases/{CASE_ID}/knowledge-queries"

# docs/04 第 4.2 節的請求範例
QUERY_REQUEST = {
    "query": "外氣風門疑似卡住時，手冊建議先檢查哪些項目？",
    "fault_analysis_id": "33333333-3333-4333-8333-333333333333",
    "source_evidence_ids": ["44444444-4444-4444-8444-444444444444"],
    "audience": "supervisor",
    "top_k": 5,
}

ANSWER_STATUSES = {"grounded", "insufficient_evidence", "conflicting_sources", "blocked_input"}


@pytest.fixture(autouse=True)
def not_logged_in():
    """每個測試都從沒有登入開始。"""
    m4_app.dependency_overrides.clear()
    yield
    m4_app.dependency_overrides.clear()


def act_as(actor_id):
    """接下來的請求都當作這個帳號在操作（測試用；等於切換 Demo 帳號）。"""
    m4_app.dependency_overrides[current_actor] = lambda: DEMO_ACCOUNTS[actor_id]


def test_four_contract_routes_exist():
    """docs/04 第 4.2、4.3 節的 4 個網址都在。"""
    paths = {(method, route.path) for route in router.routes for method in route.methods}
    assert paths >= {
        ("POST", "/api/v1/cases/{case_id}/knowledge-queries"),
        ("GET", "/api/v1/knowledge-answers/{knowledge_answer_id}"),
        ("GET", "/api/v1/knowledge/documents/{document_id}/chunks/{chunk_id}"),
        ("POST", "/api/v1/knowledge/reindex"),
    }


def test_create_query_returns_201_with_contract_fields():
    response = client.post(QUERY_URL, json=QUERY_REQUEST)
    assert response.status_code == 201, response.text
    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.case_id == CASE_ID
    assert envelope.module == "maintenance_knowledge_rag"
    assert envelope.model_version
    data = envelope.data
    assert {"knowledge_answer_id", "answer", "answer_status", "refusal_reason", "retrieval"} <= set(data)
    assert data["answer_status"] in ANSWER_STATUSES
    assert {"index_version", "returned_k"} <= set(data["retrieval"])


def test_citation_keeps_m4_fields():
    """引用除了 type、id，M4 自己的欄位（citation_id、頁碼、摘錄……）都要保留（docs/06 第 5.2 節）。"""
    evidence = client.post(QUERY_URL, json=QUERY_REQUEST).json()["evidence"][0]
    assert evidence["type"] == "document_chunk"
    for field in ("citation_id", "document_id", "document_title", "document_version", "page", "section",
                  "chunk_id", "excerpt", "score"):
        assert field in evidence, f"evidence 少了 {field}"


def test_only_query_is_required():
    """fault_analysis_id、source_evidence_ids、audience、top_k 都可以不填。"""
    response = client.post(QUERY_URL, json={"query": "濾網多久要檢查一次？"})
    assert response.status_code == 201, response.text


@pytest.mark.parametrize("body, field", [
    ({}, "body.query"),
    ({"query": "   "}, "body.query"),
    ({"query": "濾網多久要檢查一次？", "top_k": 6}, "body.top_k"),
    ({"query": "濾網多久要檢查一次？", "top_k": 0}, "body.top_k"),
])
def test_invalid_query_returns_400(body, field):
    """query 不可空白；top_k 上限是 5（docs/04 第 4.2 節）。"""
    response = client.post(QUERY_URL, json=body)
    assert response.status_code == 400, response.text
    envelope = ErrorEnvelope.model_validate(response.json())
    assert envelope.error.code == "INVALID_REQUEST"
    assert field in {item["field"] for item in envelope.error.details["fields"]}


def test_read_answer_returns_requested_id():
    response = client.get(f"/api/v1/knowledge-answers/{ANSWER_ID}")
    assert response.status_code == 200, response.text
    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.data["knowledge_answer_id"] == ANSWER_ID
    assert envelope.data["answer_status"] in ANSWER_STATUSES


def test_read_chunk_returns_page_and_text():
    """原文段落要有頁碼和原文，才開得回引用的位置；不屬於任何案件，case_id 是 null。"""
    response = client.get("/api/v1/knowledge/documents/doc-a/chunks/doc-a-p001-c01")
    assert response.status_code == 200, response.text
    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.case_id is None
    assert (envelope.data["document_id"], envelope.data["chunk_id"]) == ("doc-a", "doc-a-p001-c01")
    assert {"page", "section", "text", "index_version"} <= set(envelope.data)


def test_reindex_requires_login():
    response = client.post("/api/v1/knowledge/reindex")
    assert response.status_code == 401
    assert ErrorEnvelope.model_validate(response.json()).error.code == "UNAUTHORIZED"


@pytest.mark.parametrize("actor_id", ["supervisor_a", "technician_a", "reporter_a", "auditor"])
def test_reindex_rejects_non_admin(actor_id):
    act_as(actor_id)
    response = client.post("/api/v1/knowledge/reindex")
    assert response.status_code == 403
    envelope = ErrorEnvelope.model_validate(response.json())
    assert (envelope.module, envelope.error.code) == ("maintenance_knowledge_rag", "FORBIDDEN")


def test_reindex_allowed_for_admin():
    act_as("admin")
    response = client.post("/api/v1/knowledge/reindex")
    assert response.status_code == 201, response.text
    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.case_id is None
    assert envelope.data["index_version"]
