"""
M5 工單流程｜第 8 步：接上 M1、M3、M4 真的紀錄（docs/05 第 5.2、5.5 節；tasks/M5 第 8 步第 1 點）

- 沒有登記過的上游紀錄，到共用資料表找真的：M1 case_inputs、M3 fault_analyses、M4 knowledge_answers
  （M2 的照片還沒寫進共用資料表 evidence，等 M2 接上資料庫再接）
- 找不到、屬於別的案件、ID 格式不對，一律 404 RECORD_NOT_FOUND，不透露那筆紀錄在哪個案件
- 用真的 M1、M3、M4 紀錄產生決策建議、建立草稿：草稿引用的就是這幾筆（ID、版本），核准前的同案檢查也認得真的紀錄

需要資料庫在跑（docker compose up -d）；測試用的是另一個 _test 資料庫，不會動到展示資料。
    pytest app/modules/work_order/tests/test_upstream.py -q
"""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.common import db
from app.common.auth import DEMO_ACCOUNTS, current_actor, install_demo_login
from app.common.errors import ApiError, register_error_handlers
from app.modules.work_order import store, upstream
from app.modules.work_order.router import router

m5_app = FastAPI()
register_error_handlers(m5_app)
install_demo_login(m5_app)
m5_app.include_router(router)
client = TestClient(m5_app)

# M1 報修資料齊全時的樣子（docs/01 第 4.2 節）
INTAKE = {"site_code": "TPE-01", "asset_id": "RTU-03", "asset_description": None,
          "symptom_summary": "二樓辦公室很悶，出風口的風是熱的", "impact_level": "medium", "safety_concern": False}
M3_VERSION = "rtu-fault-rf-v1"
M4_INDEX = "rtu-kb-v2-8b27bab2"


@pytest.fixture(autouse=True)
def clean_start(use_test_database):
    upstream.reset()
    m5_app.dependency_overrides.clear()
    yield
    m5_app.dependency_overrides.clear()


def new_case():
    case_id = str(uuid4())
    store.set_case_state(case_id, "PENDING_ANALYSIS")
    return case_id


def m1_intake(case_id):
    """M1 寫進共用資料表的報修紀錄。"""
    record_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO case_inputs (case_input_id, case_id, version, data) VALUES (%s, %s, 1, %s)",
                     (record_id, case_id, Jsonb(INTAKE)))
    return record_id


def m3_analysis(case_id, label="oa_damper_stuck", confidence=0.87, low_confidence=False):
    """M3 寫進共用資料表的故障分析（欄位跟 app/modules/fault_analysis/store.insert_analysis 一樣）。"""
    record_id = str(uuid4())
    record = {"fault_analysis_id": record_id, "case_id": case_id, "label": label, "confidence": confidence,
              "low_confidence": low_confidence, "model_version": M3_VERSION, "status": "success"}
    with db.connect() as conn:
        conn.execute("INSERT INTO fault_analyses (fault_analysis_id, case_id, label, confidence, low_confidence, "
                     "model_version, data) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                     (record_id, case_id, label, confidence, low_confidence, M3_VERSION, Jsonb(record)))
    return record_id


def m4_answer(case_id, answer_status="grounded"):
    """M4 寫進共用資料表的查手冊回答（欄位跟 app/modules/knowledge/store.py 一樣）。"""
    record_id = str(uuid4())
    grounded = answer_status == "grounded"
    with db.connect() as conn:
        conn.execute("INSERT INTO knowledge_answers (knowledge_answer_id, case_id, query, answer, answer_status, "
                     "refusal_reason, model_version, index_version, data) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                     (record_id, case_id, "外氣風門卡住時，依手冊要檢查哪些項目？",
                      "依核准文件，先比對風門命令與回授。" if grounded else None, answer_status,
                      None if grounded else "手冊沒有足夠依據", "rule-baseline-v1", M4_INDEX,
                      Jsonb({"method": "baseline", "evidence": []})))
    return record_id


def not_found(record_type, record_id, case_id):
    """讀不到時的錯誤：一律 404 RECORD_NOT_FOUND。"""
    with pytest.raises(ApiError) as caught:
        upstream.get(record_type, record_id, case_id)
    return caught.value


# ---------- 讀真的紀錄 ----------

def test_reads_a_real_m3_analysis():
    """M3 存在共用資料表的分析：M5 讀得到類別、信心、低信心，版本是 M3 的模型版本。"""
    case_id = new_case()
    analysis_id = m3_analysis(case_id, low_confidence=True, confidence=0.45)
    record = upstream.get("fault_analysis", analysis_id, case_id)
    assert (record["record_type"], record["id"], record["case_id"], record["version"]) == (
        "fault_analysis", analysis_id, case_id, M3_VERSION)
    assert (record["data"]["label"], record["data"]["confidence"], record["data"]["low_confidence"]) == (
        "oa_damper_stuck", 0.45, True)
    assert upstream.case_of("fault_analysis", analysis_id) == case_id


def test_reads_real_m1_intakes_and_m4_answers():
    """M1 的報修、M4 的回答也從共用資料表讀；M4 的版本用索引版本，回答狀態和拒答原因都帶著。"""
    case_id = new_case()
    intake = upstream.get("intake", m1_intake(case_id), case_id)
    assert (intake["version"], intake["data"]["asset_id"]) == ("intake-v1", "RTU-03")
    answer = upstream.get("knowledge_answer", m4_answer(case_id, "insufficient_evidence"), case_id)
    assert answer["version"] == M4_INDEX
    assert (answer["data"]["answer_status"], answer["data"]["answer"], answer["data"]["refusal_reason"]) == (
        "insufficient_evidence", None, "手冊沒有足夠依據")


@pytest.mark.parametrize("record_type,make", [("intake", m1_intake), ("fault_analysis", m3_analysis),
                                               ("knowledge_answer", m4_answer)])
def test_real_record_of_another_case_is_not_found(record_type, make):
    """別的案件的真紀錄：跟找不到一樣回 404，錯誤裡不寫那筆紀錄在哪個案件（docs/06 第 5.2 節）。"""
    case_id, other_case = new_case(), new_case()
    error = not_found(record_type, make(other_case), case_id)
    assert (error.status_code, error.code) == (404, "RECORD_NOT_FOUND")
    assert other_case not in str(error.details) and other_case not in error.message


@pytest.mark.parametrize("record_id", ["not-a-uuid", str(uuid4()), ""])
def test_unknown_or_malformed_ids_are_not_found(record_id):
    case_id = new_case()
    assert not_found("fault_analysis", record_id, case_id).status_code == 404
    assert upstream.case_of("fault_analysis", record_id) is None


def test_lists_a_cases_real_records_newest_first():
    """交接頁要列出這個案件有哪些 M1 報修、M4 回答（最新的在前面）；別的案件的不列。"""
    case_id, other_case = new_case(), new_case()
    older, newer = m4_answer(case_id), m4_answer(case_id)
    m4_answer(other_case)
    with db.connect() as conn:  # 讓兩筆的時間分得出先後
        conn.execute("UPDATE knowledge_answers SET created_at = created_at - interval '1 minute' "
                     "WHERE knowledge_answer_id = %s", (older,))
    assert [record["id"] for record in upstream.list_for_case("knowledge_answer", case_id)] == [newer, older]
    assert upstream.list_for_case("intake", case_id) == []


# ---------- 用真的紀錄走 API ----------

def act_as(actor_id):
    m5_app.dependency_overrides[current_actor] = lambda: DEMO_ACCOUNTS[actor_id]


def test_suggestion_and_draft_cite_the_real_records():
    """用真的 M1、M3、M4 紀錄產生建議、建立草稿：草稿的證據引用就是這三筆，版本跟上游一樣；核准也過得了同案檢查。"""
    case_id = new_case()
    ids = {"intake_id": m1_intake(case_id), "fault_analysis_id": m3_analysis(case_id),
           "knowledge_answer_id": m4_answer(case_id)}
    act_as("supervisor_a")
    suggestion = client.post(f"/api/v1/cases/{case_id}/decision-suggestions",
                             json={**ids, "evidence_ids": [], "method": "rule_baseline"})
    assert suggestion.status_code == 200, suggestion.text
    data = suggestion.json()["data"]
    draft = client.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers={"Idempotency-Key": str(uuid4())},
                        json={"decision_suggestion_id": data["decision_suggestion_id"], "title": data["suggested_title"],
                              "priority": data["suggested_priority"], "recommended_actions": data["suggested_actions"]})
    assert draft.status_code == 201, draft.text
    cited = {(ref["record_type"], ref["id"], ref["version"]) for ref in draft.json()["evidence"]}
    assert cited == {("intake", ids["intake_id"], "intake-v1"), ("fault_analysis", ids["fault_analysis_id"], M3_VERSION),
                     ("knowledge_answer", ids["knowledge_answer_id"], M4_INDEX)}
    work_order = draft.json()["data"]
    approved = client.post(f"/api/v1/work-orders/{work_order['work_order_id']}/actions",
                           headers={"Idempotency-Key": str(uuid4())},
                           json={"action": "approve", "expected_version": work_order["version"]})
    assert approved.status_code == 200, approved.text
    assert store.require_case(case_id) == "APPROVED"


def test_suggestion_citing_a_real_record_of_another_case_returns_404():
    case_id, other_case = new_case(), new_case()
    act_as("supervisor_a")
    response = client.post(f"/api/v1/cases/{case_id}/decision-suggestions", json={
        "intake_id": m1_intake(case_id), "fault_analysis_id": m3_analysis(other_case),
        "knowledge_answer_id": m4_answer(case_id), "method": "rule_baseline"})
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "RECORD_NOT_FOUND"
    assert other_case not in response.text
