"""
共用案件頁 API｜測試（GET /api/v1/cases/{case_id}；docs/06 第 3、5.1、5.2 節）

- 整合案件視圖：案件狀態、狀態怎麼變過來的、五個模組各有哪些紀錄（只列編號、版本和重點欄位）
- 主管、稽核看全部；技師只看工單指派給自己的；報修者只看自己的，而且只有非敏感的狀態；Demo 管理 403
- 看不到的案件一律回 404，跟不存在的案件回一模一樣的內容（不洩漏 ID 存不存在），
  並在那個案件的稽核紀錄留下一筆安全紀錄，紀錄裡不寫進案件的內容
- 安全紀錄接在同一條雜湊鏈上，M5 的防竄改檢查仍然正確

需要資料庫在跑（docker compose up -d）；用的是 _test 資料庫。
    pytest tests/common/test_cases.py -q
"""

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.common import audit, db
from app.main import app
from app.modules.work_order import store

_browsers: dict[str, TestClient] = {}


@pytest.fixture(autouse=True)
def clean_start(use_test_database):
    """每個測試都從空的測試資料庫開始，每個帳號重新登入。"""
    _browsers.clear()


def as_user(account_id=None):
    """用真的 Demo 登入開一個「瀏覽器」；同一個測試裡，同一個帳號共用一個。"""
    if account_id is None:
        return TestClient(app)
    if account_id not in _browsers:
        browser = TestClient(app)
        assert browser.post("/api/v1/demo/session", json={"account_id": account_id}).status_code == 200
        _browsers[account_id] = browser
    return _browsers[account_id]


def new_case(state="INTAKE_DRAFT", reporter_id="reporter_b"):
    """建立一個案件，模擬 M1 用報修者的身分建立的。"""
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state, reporter_id, site_code) VALUES (%s, %s, %s, 'TY-PLANT-01')",
                     (case_id, state, reporter_id))
    return case_id


def key():
    return {"Idempotency-Key": str(uuid4())}


def case_with_work_order(assignee="technician_a", reporter_id="reporter_b"):
    """用 M5 的 API 做出一張已指派的工單。回傳 (case_id, work_order_id)。"""
    case_id = new_case("PENDING_ANALYSIS", reporter_id)
    supervisor = as_user("supervisor_a")
    draft = supervisor.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key(),
                            json={"title": "檢查 RTU 外氣風門作動", "priority": "high"})
    assert draft.status_code == 201, draft.text
    work_order_id = draft.json()["data"]["work_order_id"]
    for action, version, fields in [("approve", 1, {}), ("assign", 2, {"assignee_id": assignee})]:
        response = supervisor.post(f"/api/v1/work-orders/{work_order_id}/actions", headers=key(),
                                   json={"action": action, "expected_version": version, **fields})
        assert response.status_code == 200, response.text
    return case_id, work_order_id


def view(case_id, account_id):
    return as_user(account_id).get(f"/api/v1/cases/{case_id}")


def case_state(case_id):
    with db.connect() as conn:
        return conn.execute("SELECT state FROM cases WHERE case_id = %s", (case_id,)).fetchone()[0]


# ---------- 誰看得到什麼 ----------

def test_case_page_is_on_the_main_app():
    """主程式已經接上共用案件頁（docs/06 第 5.1 節的必備端點）；沒登入回 401。"""
    assert "get" in app.openapi()["paths"]["/api/v1/cases/{case_id}"]
    assert as_user().get(f"/api/v1/cases/{uuid4()}").status_code == 401


def test_supervisor_and_auditor_see_the_whole_case():
    """主管、稽核看得到完整的案件視圖：狀態、報修者、工單摘要、狀態變化的歷程。"""
    case_id, work_order_id = case_with_work_order()
    for account_id in ("supervisor_a", "auditor"):
        response = view(case_id, account_id)
        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["module"], body["case_id"], body["model_version"]) == ("common", case_id, "case-view-v1")
        data = body["data"]
        assert (data["case"]["state"], data["case"]["reporter_id"]) == ("ASSIGNED", "reporter_b")
        assert (data["work_order"]["work_order_id"], data["work_order"]["assignee_id"]) == (work_order_id, "technician_a")
        assert [step["action"] for step in data["state_transitions"]] == ["create_draft", "approve", "assign"]


def test_view_lists_records_from_each_module():
    """M1～M4 存進共用資料表的紀錄都列得出來（只有編號與重點欄位，不回傳檔案位置），別的案件的不會混進來。"""
    case_id, other_case = new_case(), new_case()
    ids = {name: str(uuid4()) for name in ("intake", "evidence", "ocr", "fault", "answer", "citation")}
    with db.connect() as conn:
        conn.execute("UPDATE cases SET case_code = 'K7Q2M9' WHERE case_id = %s", (case_id,))
        conn.execute("INSERT INTO case_inputs (case_input_id, case_id, version, data) VALUES (%s, %s, 2, '{}')",
                     (ids["intake"], case_id))
        conn.execute("INSERT INTO evidence (evidence_id, case_id, file_path, sha256, content_type, created_by) "
                     "VALUES (%s, %s, 'evidence/panel.jpg', 'abc123', 'image/jpeg', 'reporter_b')",
                     (ids["evidence"], case_id))
        conn.execute("INSERT INTO ocr_results (ocr_result_id, evidence_id, case_id, model_version) "
                     "VALUES (%s, %s, %s, 'ocr-v1')", (ids["ocr"], ids["evidence"], case_id))
        conn.execute("INSERT INTO fault_analyses (fault_analysis_id, case_id, label, confidence, low_confidence, "
                     "model_version) VALUES (%s, %s, 'oa_damper_stuck', 0.87, false, 'rtu-fault-v1.0.0')",
                     (ids["fault"], case_id))
        conn.execute("INSERT INTO knowledge_documents (document_id, title, document_version, sha256) "
                     "VALUES ('RT-SVD03N-EN', 'ReliaTel 手冊', 'rev-2024', 'def456')")
        conn.execute("INSERT INTO knowledge_answers (knowledge_answer_id, case_id, query, answer_status, refusal_reason, "
                     "model_version, index_version) VALUES (%s, %s, '外氣風門卡住，先檢查什麼？', 'conflicting_sources', "
                     "'兩份手冊寫的不一樣', 'gemma4:12b-it-q4_K_M', 'rtu-kb-v1.0.0')", (ids["answer"], case_id))
        conn.execute("INSERT INTO citations (citation_id, case_id, knowledge_answer_id, document_id, page, section) "
                     "VALUES (%s, %s, %s, 'RT-SVD03N-EN', 12, '外氣風門')", (ids["citation"], case_id, ids["answer"]))
        conn.execute("INSERT INTO fault_analyses (fault_analysis_id, case_id, model_version) "
                     "VALUES (%s, %s, 'rtu-fault-v1.0.0')", (str(uuid4()), other_case))

    data = view(case_id, "supervisor_a").json()["data"]
    assert data["case"]["case_code"] == "K7Q2M9"
    assert [(item["case_input_id"], item["version"]) for item in data["intake"]] == [(ids["intake"], 2)]
    assert [(item["evidence_id"], item["sha256"]) for item in data["evidence"]] == [(ids["evidence"], "abc123")]
    assert "file_path" not in data["evidence"][0]
    assert [(item["ocr_result_id"], item["review_status"]) for item in data["ocr_results"]] == [(ids["ocr"], "unreviewed")]
    assert [(item["fault_analysis_id"], item["label"], item["confidence"]) for item in data["fault_analyses"]] == [
        (ids["fault"], "oa_damper_stuck", 0.87)]
    assert [(item["knowledge_answer_id"], item["answer_status"], item["refusal_reason"], item["index_version"])
            for item in data["knowledge_answers"]] == [
        (ids["answer"], "conflicting_sources", "兩份手冊寫的不一樣", "rtu-kb-v1.0.0")]
    assert [(item["knowledge_answer_id"], item["document_id"], item["page"]) for item in data["citations"]] == [
        (ids["answer"], "RT-SVD03N-EN", 12)]
    assert data["work_order"] is None


def test_reporter_sees_only_own_case_status():
    """報修者看自己的案件：只有非敏感的狀態，看不到工單、證據、分析這些內容（docs/06 第 3 節）。"""
    case_id, _ = case_with_work_order(reporter_id="reporter_a")
    response = view(case_id, "reporter_a")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert list(data) == ["case"]
    assert set(data["case"]) == {"case_id", "state", "created_at", "updated_at"}
    assert data["case"]["state"] == "ASSIGNED"


def test_reporter_cannot_see_another_reporters_case():
    """報修者看別人的案件：回 404，跟不存在的案件一模一樣；狀態不變；那個案件留下一筆安全紀錄（M5-SEC-010）。"""
    case_id = new_case("INTAKE_DRAFT", reporter_id="reporter_b")
    response = view(case_id, "reporter_a")
    missing = view(str(uuid4()), "reporter_a")
    assert response.status_code == missing.status_code == 404
    assert response.json()["error"] == missing.json()["error"]
    assert response.json()["error"]["code"] == "CASE_NOT_FOUND"
    assert case_state(case_id) == "INTAKE_DRAFT"

    [event] = audit.list_for_case(case_id)
    assert (event["action"], event["attempted_action"], event["actor_id"], event["role"]) == (
        "security_rejection", "read_case", "reporter_a", "reporter")
    assert event["reason"] == "NOT_CASE_REPORTER"
    assert "reporter_b" not in json.dumps(event, ensure_ascii=False)  # 不寫進案件本身的資料


def test_technician_sees_only_assigned_cases():
    """技師只看得到工單指派給自己的案件；別人的、還沒有工單的，一律 404 並留下安全紀錄。"""
    case_id, _ = case_with_work_order(assignee="technician_a")
    assert view(case_id, "technician_a").status_code == 200
    assert view(case_id, "technician_b").status_code == 404
    assert view(new_case(), "technician_a").status_code == 404
    rejection = audit.list_for_case(case_id)[-1]
    assert (rejection["action"], rejection["actor_id"], rejection["reason"]) == (
        "security_rejection", "technician_b", "NOT_ASSIGNED")


def test_other_roles_are_forbidden():
    """Demo 管理不能看案件：回 403。"""
    case_id = new_case()
    response = view(case_id, "admin")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


def test_unknown_or_malformed_case_returns_404():
    """找不到的案件、ID 格式不對：回 404，不會變成 500。"""
    for case_id in (str(uuid4()), "not-a-uuid"):
        response = view(case_id, "supervisor_a")
        assert response.status_code == 404, case_id
        assert response.json()["error"]["code"] == "CASE_NOT_FOUND"


def test_rejected_reads_keep_the_audit_chain_valid():
    """被擋下的查看接在同一條雜湊鏈上：M5 的紀錄、案件頁的安全紀錄混在一起，防竄改檢查一樣通過。"""
    case_id, work_order_id = case_with_work_order()
    assert view(case_id, "reporter_a").status_code == 404
    response = as_user("technician_a").post(f"/api/v1/work-orders/{work_order_id}/actions", headers=key(),
                                            json={"action": "start_work", "expected_version": 3})
    assert response.status_code == 200, response.text

    events = audit.list_for_case(case_id)
    assert [event["action"] for event in events] == [
        "create_draft", "approve", "assign", "security_rejection", "start_work"]
    assert audit.verify_chain(events) and store.verify_audit_chain(events)
    m5_view = as_user("auditor").get(f"/api/v1/work-orders/{work_order_id}/audit-events").json()["data"]
    assert [event["action"] for event in m5_view["audit_events"]] == [event["action"] for event in events]
