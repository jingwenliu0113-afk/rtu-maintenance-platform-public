"""
M4 維修知識查證｜API 測試

第 1 步：4 個網址都在、一律回共同格式、輸入不合格回 400、重建索引只有 Demo 管理可以用。
第 4 步（規則版）：
- 查手冊用全文檢索找前 5 段原文，回答存進 knowledge_answers、引用存進 citations，並寫稽核紀錄
- 找不到就是證據不足（insufficient_evidence），一定寫拒答原因，不憑空回答
- 誰可以查：主管、被指派的技師；看不到的案件回 404；報修者、稽核、Demo 管理不能查
- 同一個 Idempotency-Key 重送只存一筆；GET 回答跟 POST 回的一樣；開得到引用的原文段落
- 還沒建索引回 503；重建索引同一組段落不重複寫入

用的是合成的迷你手冊（synthetic_corpus.py），不是真的手冊。需要資料庫在跑（docker compose up -d），
測試用的是另一個 _test 資料庫，不會動到展示資料。
    pytest app/modules/knowledge -q
"""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common import audit, db
from app.common.auth import DEMO_ACCOUNTS, current_actor, install_demo_login
from app.common.errors import register_error_handlers
from app.common.schemas import ErrorEnvelope, SuccessEnvelope
from app.modules.knowledge import index
from app.modules.knowledge.router import router
from app.modules.knowledge.tests.synthetic_corpus import GUIDE, PASSAGES, write_corpus

# 用一個只掛 M4 的小 app 來測：其他模組就算壞了，也不影響 M4 的測試。
m4_app = FastAPI()
register_error_handlers(m4_app)
install_demo_login(m4_app)
m4_app.include_router(router)
client = TestClient(m4_app)

DAMPER_QUESTION = "外氣風門卡住要先檢查什麼？"
ANSWER_STATUSES = {"grounded", "insufficient_evidence", "conflicting_sources", "blocked_input"}


@pytest.fixture(autouse=True)
def clean_start(use_test_database, tmp_path, monkeypatch):
    """每個測試都從空的測試資料庫開始、沒有登入；重建索引改用暫存資料夾裡的合成手冊。"""
    chunks_path, release_dir = write_corpus(tmp_path / "corpus")
    monkeypatch.setattr(index, "DEFAULT_CHUNKS", chunks_path)
    monkeypatch.setattr(index, "RELEASE_DIR", release_dir)
    m4_app.dependency_overrides.clear()
    yield
    m4_app.dependency_overrides.clear()


@pytest.fixture
def indexed():
    """建好合成手冊的索引，回傳索引版本。"""
    return index.build_index("test")["index_version"]


def act_as(actor_id):
    """接下來的請求都當作這個帳號在操作（測試用；等於切換 Demo 帳號）。"""
    m4_app.dependency_overrides[current_actor] = lambda: DEMO_ACCOUNTS[actor_id]


def new_case(state="PENDING_ANALYSIS"):
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state, reporter_id) VALUES (%s, %s, 'reporter_a')", (case_id, state))
    return case_id


def ask(case_id, query=DAMPER_QUESTION, headers=None, **fields):
    return client.post(f"/api/v1/cases/{case_id}/knowledge-queries", json={"query": query, **fields},
                       headers=headers or {})


def count(table, case_id):
    with db.connect() as conn:
        return conn.execute(f"SELECT count(*) FROM {table} WHERE case_id = %s", (case_id,)).fetchone()[0]


# ---------- 網址與格式 ----------

def test_four_contract_routes_exist():
    """docs/04 第 4.2、4.3 節的 4 個網址都在。"""
    paths = {(method, route.path) for route in router.routes for method in route.methods}
    assert paths >= {
        ("POST", "/api/v1/cases/{case_id}/knowledge-queries"),
        ("GET", "/api/v1/knowledge-answers/{knowledge_answer_id}"),
        ("GET", "/api/v1/knowledge/documents/{document_id}/chunks/{chunk_id}"),
        ("POST", "/api/v1/knowledge/reindex"),
    }


@pytest.mark.parametrize("body, field", [
    ({}, "body.query"),
    ({"query": "   "}, "body.query"),
    ({"query": "濾網多久要檢查一次？", "top_k": 6}, "body.top_k"),
    ({"query": "濾網多久要檢查一次？", "top_k": 0}, "body.top_k"),
])
def test_invalid_query_returns_400(body, field):
    """query 不可空白；top_k 上限是 5（docs/04 第 4.2 節）。"""
    act_as("supervisor_a")
    response = client.post(f"/api/v1/cases/{new_case()}/knowledge-queries", json=body)
    assert response.status_code == 400, response.text
    envelope = ErrorEnvelope.model_validate(response.json())
    assert envelope.error.code == "INVALID_REQUEST"
    assert field in {item["field"] for item in envelope.error.details["fields"]}


# ---------- 規則版查手冊 ----------

def test_baseline_returns_manual_passages_with_citations(indexed):
    act_as("supervisor_a")
    case_id = new_case()
    fault_analysis_id = str(uuid4())  # 引用的故障分析要真的屬於這個案件，不然回 404
    with db.connect() as conn:
        conn.execute("INSERT INTO fault_analyses (fault_analysis_id, case_id, label, confidence, model_version) "
                     "VALUES (%s, %s, 'oa_damper_stuck', 0.87, 'test-model')", (fault_analysis_id, case_id))
    response = ask(case_id, fault_analysis_id=fault_analysis_id)
    assert response.status_code == 201, response.text
    envelope = SuccessEnvelope.model_validate(response.json())
    assert (envelope.case_id, envelope.module, envelope.model_version) == (
        case_id, "maintenance_knowledge_rag", "keyword-baseline-v1")
    data = envelope.data
    assert data["answer_status"] == "grounded"
    assert data["refusal_reason"] is None
    assert data["retrieval"]["index_version"] == indexed
    assert data["retrieval"]["returned_k"] == len(envelope.evidence) >= 1
    top = response.json()["evidence"][0]
    assert top["chunk_id"] == f"{GUIDE}-p010-c01"   # 風門故障偵測那段排第一
    assert top["citation_id"] == "C1"
    for field in ("document_id", "document_title", "document_version", "page", "section", "excerpt", "score"):
        assert top[field] not in (None, ""), field
    # 引用帶著回答建立時的索引版本（之後換了索引，打開的還是這一段）
    assert top["source_url"] == f"/api/v1/knowledge/documents/{GUIDE}/chunks/{GUIDE}-p010-c01?index_version={indexed}"
    assert envelope.needs_human_review  # 規則版只列原文，要人讀過


def test_answer_citations_and_audit_are_saved_together(indexed):
    act_as("supervisor_a")
    case_id = new_case()
    body = ask(case_id).json()
    answer_id = body["data"]["knowledge_answer_id"]
    with db.connect() as conn:
        saved = conn.execute("SELECT case_id::text, answer_status, model_version, index_version FROM knowledge_answers "
                             "WHERE knowledge_answer_id = %s", (answer_id,)).fetchone()
        cited = conn.execute("SELECT chunk_id FROM citations WHERE knowledge_answer_id = %s ORDER BY chunk_id",
                             (answer_id,)).fetchall()
    assert saved == (case_id, "grounded", "keyword-baseline-v1", indexed)
    assert sorted(row[0] for row in cited) == sorted(item["chunk_id"] for item in body["evidence"])
    events = [event for event in audit.list_for_case(case_id) if event["action"] == "knowledge_query"]
    assert len(events) == 1
    assert (events[0]["actor_id"], events[0]["index_version"], events[0]["after"]["knowledge_answer_id"]) == (
        "supervisor_a", indexed, answer_id)
    assert audit.verify_chain(audit.list_for_case(case_id))


def test_top_k_limits_returned_passages(indexed):
    act_as("supervisor_a")
    assert len(ask(new_case(), top_k=1).json()["evidence"]) == 1


def test_rare_terms_outrank_common_ones(indexed):
    """高壓開關的段落要排在「一直提到 compressor」的段落前面（少見的詞權重比較重）。"""
    act_as("supervisor_a")
    evidence = ask(new_case(), "壓縮機的高壓開關跳脫後會怎樣？").json()["evidence"]
    assert evidence[0]["chunk_id"] == f"{GUIDE}-p011-c01"


@pytest.mark.parametrize("query", ["今天天氣如何？", "Carrier warranty"])
def test_nothing_found_is_insufficient_evidence_with_reason(indexed, query):
    """找不到就回證據不足、寫拒答原因，不憑空回答（docs/04 第 4.2、9 節）。"""
    act_as("supervisor_a")
    case_id = new_case()
    response = ask(case_id, query)
    assert response.status_code == 201, response.text
    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.data["answer_status"] == "insufficient_evidence"
    assert envelope.data["answer"] is None
    assert "資深人員" in envelope.data["refusal_reason"]
    assert (envelope.status, envelope.needs_human_review, envelope.evidence) == ("needs_review", True, [])
    assert count("knowledge_answers", case_id) == 1


def test_index_not_built_returns_503():
    act_as("supervisor_a")
    response = ask(new_case())
    assert response.status_code == 503
    envelope = ErrorEnvelope.model_validate(response.json())
    assert (envelope.error.code, envelope.error.retryable) == ("INDEX_NOT_READY", True)


# ---------- 誰可以查 ----------

def test_query_requires_login(indexed):
    response = ask(new_case())
    assert response.status_code == 401
    assert ErrorEnvelope.model_validate(response.json()).error.code == "UNAUTHORIZED"


@pytest.mark.parametrize("actor_id", ["reporter_a", "auditor", "admin"])
def test_other_roles_cannot_query(indexed, actor_id):
    act_as(actor_id)
    case_id = new_case()
    response = ask(case_id)
    assert response.status_code == 403
    assert ErrorEnvelope.model_validate(response.json()).error.code == "FORBIDDEN"
    assert count("knowledge_answers", case_id) == 0


def test_unknown_or_hidden_case_returns_same_404(indexed):
    """不存在的案件、沒指派給自己的案件，回一模一樣的 404（不透露案件存不存在）。"""
    act_as("supervisor_a")
    missing = ask(str(uuid4()))
    act_as("technician_a")
    hidden_case = new_case()
    hidden = ask(hidden_case)
    assert missing.status_code == hidden.status_code == 404
    assert missing.json()["error"] == hidden.json()["error"]
    assert count("knowledge_answers", hidden_case) == 0


def test_assigned_technician_can_query(indexed):
    act_as("technician_a")
    case_id = new_case("IN_PROGRESS")
    with db.connect() as conn:
        conn.execute("INSERT INTO work_orders (work_order_id, case_id, created_by, data) "
                     "VALUES (%s, %s, 'supervisor_a', '{\"assignee_id\": \"technician_a\"}')", (str(uuid4()), case_id))
    assert ask(case_id).status_code == 201


# ---------- 防重複送出 ----------

def test_same_idempotency_key_saves_one_answer(indexed):
    act_as("supervisor_a")
    case_id = new_case()
    first = ask(case_id, headers={"Idempotency-Key": "k1"})
    again = ask(case_id, headers={"Idempotency-Key": "k1"})
    assert first.status_code == again.status_code == 201
    assert first.json()["data"]["knowledge_answer_id"] == again.json()["data"]["knowledge_answer_id"]
    assert count("knowledge_answers", case_id) == 1


def test_same_key_with_different_question_returns_409(indexed):
    act_as("supervisor_a")
    case_id = new_case()
    ask(case_id, headers={"Idempotency-Key": "k2"})
    response = ask(case_id, "濾網多久要檢查一次？", headers={"Idempotency-Key": "k2"})
    assert response.status_code == 409
    assert ErrorEnvelope.model_validate(response.json()).error.code == "IDEMPOTENCY_KEY_REUSED"
    assert count("knowledge_answers", case_id) == 1


# ---------- 讀回答、開原文 ----------

def test_read_answer_matches_what_query_returned(indexed):
    act_as("supervisor_a")
    posted = ask(new_case()).json()
    answer_id = posted["data"]["knowledge_answer_id"]
    for reader in ("supervisor_a", "auditor"):
        act_as(reader)
        response = client.get(f"/api/v1/knowledge-answers/{answer_id}")
        assert response.status_code == 200, response.text
        read = response.json()
        assert (read["data"], read["evidence"], read["case_id"]) == (posted["data"], posted["evidence"],
                                                                      posted["case_id"])
        assert read["data"]["answer_status"] in ANSWER_STATUSES


@pytest.mark.parametrize("answer_id", [str(uuid4()), "not-a-uuid"])
def test_unknown_answer_returns_404(indexed, answer_id):
    act_as("supervisor_a")
    response = client.get(f"/api/v1/knowledge-answers/{answer_id}")
    assert response.status_code == 404
    assert ErrorEnvelope.model_validate(response.json()).error.code == "KNOWLEDGE_ANSWER_NOT_FOUND"


def test_answer_of_hidden_case_returns_404_and_reporter_gets_403(indexed):
    act_as("supervisor_a")
    answer_id = ask(new_case()).json()["data"]["knowledge_answer_id"]
    act_as("technician_b")
    assert client.get(f"/api/v1/knowledge-answers/{answer_id}").status_code == 404
    act_as("reporter_a")
    assert client.get(f"/api/v1/knowledge-answers/{answer_id}").status_code == 403


def test_open_cited_chunk(indexed):
    """引用開得到那一段原文和 PDF 頁碼（不是文件首頁）；手冊內容不屬於任何案件，case_id 是 null。"""
    act_as("technician_a")
    response = client.get(f"/api/v1/knowledge/documents/{GUIDE}/chunks/{GUIDE}-p010-c01")
    assert response.status_code == 200, response.text
    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.case_id is None
    assert (envelope.data["page"], envelope.data["section"], envelope.data["index_version"]) == (
        10, "Outdoor Air Damper Fault Detection", indexed)
    assert envelope.data["text"].startswith("Outdoor Air Damper Fault Detection")


def test_unknown_chunk_returns_404_and_login_is_required(indexed):
    act_as("supervisor_a")
    assert client.get(f"/api/v1/knowledge/documents/{GUIDE}/chunks/{GUIDE}-p999-c01").status_code == 404
    m4_app.dependency_overrides.clear()
    assert client.get(f"/api/v1/knowledge/documents/{GUIDE}/chunks/{GUIDE}-p010-c01").status_code == 401


def test_citation_stays_on_the_index_version_of_the_answer(indexed, tmp_path):
    """
    換了索引、同一個 chunk_id 的內容變了：舊回答的引用連結開到的還是回答建立時那一版的原文；
    指定的版本沒有這段就回 404，不會改開別的版本。
    """
    act_as("supervisor_a")
    old_answer = ask(new_case()).json()
    top = old_answer["evidence"][0]
    assert top["chunk_id"] == f"{GUIDE}-p010-c01"

    changed = [(GUIDE, 10, "Outdoor Air Damper Fault Detection",
                "Outdoor Air Damper Fault Detection\nRevised text: check the outdoor air damper actuator first.")]
    changed += [passage for passage in PASSAGES if passage[1] != 10]
    new_version = index.build_index("test", *write_corpus(tmp_path / "new", changed))["index_version"]
    assert new_version != indexed

    pinned = client.get(top["source_url"]).json()["data"]
    assert (pinned["index_version"], pinned["index_active"]) == (indexed, False)
    assert "compares the commanded outdoor air damper position" in pinned["text"]
    latest = client.get(f"/api/v1/knowledge/documents/{GUIDE}/chunks/{GUIDE}-p010-c01").json()["data"]
    assert latest["index_version"] == new_version and latest["text"].endswith("actuator first.")
    missing = client.get(f"/api/v1/knowledge/documents/{GUIDE}/chunks/{GUIDE}-p010-c01?index_version=rtu-kb-v1-00000000")
    assert missing.status_code == 404


# ---------- 重建索引 ----------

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


def test_reindex_builds_once_and_is_audited():
    act_as("admin")
    first = client.post("/api/v1/knowledge/reindex")
    again = client.post("/api/v1/knowledge/reindex")
    assert first.status_code == again.status_code == 201, first.text
    assert (first.json()["data"]["created"], again.json()["data"]["created"]) == (True, False)
    assert first.json()["data"]["index_version"] == again.json()["data"]["index_version"]
    with db.connect() as conn:
        actions = [row[0] for row in conn.execute(
            "SELECT action FROM audit_logs WHERE module = 'maintenance_knowledge_rag' ORDER BY sequence_no")]
    assert actions == ["knowledge_reindex", "knowledge_reindex"]


def test_reindex_without_sources_returns_409(monkeypatch, tmp_path):
    monkeypatch.setattr(index, "DEFAULT_CHUNKS", tmp_path / "missing.jsonl")
    act_as("admin")
    response = client.post("/api/v1/knowledge/reindex")
    assert response.status_code == 409
    assert ErrorEnvelope.model_validate(response.json()).error.code == "INDEX_SOURCE_NOT_READY"
