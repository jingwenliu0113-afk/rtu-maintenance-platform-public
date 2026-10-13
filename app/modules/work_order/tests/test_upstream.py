"""
M5 工單流程｜第 8 步：接上 M1、M3、M4 真的紀錄（docs/05 第 5.2、5.5 節；tasks/M5 第 8 步第 1 點）

- 沒有登記過的上游紀錄，到共用資料表找真的：M1 case_inputs、M3 fault_analyses、M4 knowledge_answers、
  M2 的照片 view evidence_current（#85；版本是 evidence-v＋修訂版號，重新辨識、覆核都會加一）
- 找不到、屬於別的案件、ID 格式不對，一律 404 RECORD_NOT_FOUND，不透露那筆紀錄在哪個案件
- 用真的 M1、M3、M4 紀錄產生決策建議、建立草稿：草稿引用的就是這幾筆（ID、版本），核准前的同案檢查也認得真的紀錄

需要資料庫在跑（docker compose up -d）；測試用的是另一個 _test 資料庫，不會動到展示資料。
    pytest app/modules/work_order/tests/test_upstream.py -q
"""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common import audit, db
from app.common.auth import DEMO_ACCOUNTS, current_actor, install_demo_login
from app.common.errors import ApiError, register_error_handlers
from app.modules.work_order import store, upstream
from app.modules.work_order.router import router
from app.modules.work_order.baseline import WARNING_MESSAGES
from app.modules.work_order.tests.conftest import (M3_VERSION, M4_INDEX, m1_intake, m1_resubmit, m2_confirm_latest, m2_photo, m2_reread,
                                                   m3_analysis, m4_answer)

m5_app = FastAPI()
register_error_handlers(m5_app)
install_demo_login(m5_app)
m5_app.include_router(router)
client = TestClient(m5_app)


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


@pytest.mark.parametrize("record_type,make", [("intake", m1_intake), ("evidence", m2_photo),
                                               ("fault_analysis", m3_analysis), ("knowledge_answer", m4_answer)])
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


def test_ai_suggestion_cites_all_three_records_attached_by_the_system(fake_model):
    """
    提示詞 v2 起模型不輸出引用：AI 版的建議照樣引用 M1、M3、M4 三筆真的紀錄（ID、版本跟上游一樣），
    是系統從這次讀的上游紀錄附上的，不靠模型照抄。
    """
    from app.modules.work_order.tests.conftest import agree

    fake_model(agree)
    case_id = new_case()
    ids = {"intake_id": m1_intake(case_id), "fault_analysis_id": m3_analysis(case_id),
           "knowledge_answer_id": m4_answer(case_id)}
    act_as("supervisor_a")
    response = client.post(f"/api/v1/cases/{case_id}/decision-suggestions", json={**ids, "evidence_ids": []})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["method"] == "llm" and not response.json()["data"]["fallback_used"]
    cited = {(ref["record_type"], ref["id"], ref["version"]) for ref in response.json()["evidence"]}
    assert cited == {("intake", ids["intake_id"], "intake-v1"), ("fault_analysis", ids["fault_analysis_id"], M3_VERSION),
                     ("knowledge_answer", ids["knowledge_answer_id"], M4_INDEX)}


def test_suggestion_citing_a_real_record_of_another_case_returns_404():
    case_id, other_case = new_case(), new_case()
    act_as("supervisor_a")
    response = client.post(f"/api/v1/cases/{case_id}/decision-suggestions", json={
        "intake_id": m1_intake(case_id), "fault_analysis_id": m3_analysis(other_case),
        "knowledge_answer_id": m4_answer(case_id), "method": "rule_baseline"})
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "RECORD_NOT_FOUND"
    assert other_case not in response.text


# ---------- M2 的照片（#85 寫進共用資料表；組長 10/11：版本 evidence-v＋修訂版號） ----------

def test_reads_a_real_m2_photo_with_its_revision():
    """M2 的照片從 view evidence_current 讀：版本是 evidence-v＋修訂版號；沒覆核時沒有有效值、要人工覆核。"""
    case_id = new_case()
    unreviewed = upstream.get("evidence", m2_photo(case_id), case_id)
    assert (unreviewed["record_type"], unreviewed["version"]) == ("evidence", "evidence-v1")
    assert unreviewed["data"]["needs_human_review"] is True and unreviewed["data"]["effective_result"] is None
    assert unreviewed["data"]["model_result"]["alarm_code"] == "E07"
    confirmed = upstream.get("evidence", m2_photo(case_id, review="confirm"), case_id)
    assert confirmed["version"] == "evidence-v2"
    assert (confirmed["data"]["needs_human_review"], confirmed["data"]["value_source"]) == (False, "human_review")
    assert confirmed["data"]["effective_result"]["alarm_code"] == "E23"


def test_lists_a_cases_photos_newest_first():
    case_id, other_case = new_case(), new_case()
    older, newer = m2_photo(case_id), m2_photo(case_id)
    m2_photo(other_case)
    with db.connect() as conn:
        conn.execute("UPDATE evidence SET created_at = created_at - interval '1 minute' WHERE evidence_id = %s", (older,))
    assert [record["id"] for record in upstream.list_for_case("evidence", case_id)] == [newer, older]


def suggest_with_photo(case_id, photo_id):
    act_as("supervisor_a")
    return client.post(f"/api/v1/cases/{case_id}/decision-suggestions",
                       json={"intake_id": m1_intake(case_id), "fault_analysis_id": m3_analysis(case_id),
                             "knowledge_answer_id": m4_answer(case_id), "evidence_ids": [photo_id],
                             "method": "rule_baseline"})


def test_suggestion_uses_a_reviewed_photo_and_cites_its_revision():
    """照片人工確認過：建議的說明帶進有效值，證據引用記下照片的 ID 和修訂版號。"""
    case_id = new_case()
    photo_id = m2_photo(case_id, review="confirm")
    response = suggest_with_photo(case_id, photo_id)
    assert response.status_code == 200, response.text
    assert "照片辨識：警報 E23、SAT 13.9 C、OAD 100 %、RAT 20.2 C（人工確認過）" in response.json()["data"]["description"]
    assert ("evidence", photo_id, "evidence-v2") in {(ref["record_type"], ref["id"], ref["version"])
                                                     for ref in response.json()["evidence"]}


def test_suggestion_with_an_unreviewed_photo_needs_review():
    """照片還沒人工確認：建議回 needs_review、加照片警告，機器讀的 E07 不進說明。"""
    case_id = new_case()
    response = suggest_with_photo(case_id, m2_photo(case_id))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "needs_review"
    assert WARNING_MESSAGES["evidence_unreviewed"] in body["warnings"]
    assert "E07" not in body["data"]["description"]


def test_suggestion_citing_a_photo_of_another_case_returns_404():
    case_id, other_case = new_case(), new_case()
    response = suggest_with_photo(case_id, m2_photo(other_case, review="confirm"))
    assert response.status_code == 404 and response.json()["error"]["code"] == "RECORD_NOT_FOUND"


def test_human_recapture_request_reaches_m5():
    """覆核的人要求重拍：view 帶出人工決定和有效品質狀態（原始 OCR 品質不改），M5 的建議寫「要重拍」。"""
    case_id = new_case()
    photo_id = m2_photo(case_id, review="request_recapture")
    data = upstream.get("evidence", photo_id, case_id)["data"]
    assert (data["review_decision"], data["effective_quality_status"], data["quality_status"]) == (
        "request_recapture", "needs_recapture", "readable")
    body = suggest_with_photo(case_id, photo_id).json()
    assert WARNING_MESSAGES["evidence_recapture"] in body["warnings"]
    assert WARNING_MESSAGES["evidence_unreviewed"] not in body["warnings"]


def draft_from(case_id, suggestion):
    data = suggestion.json()["data"]
    return client.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers={"Idempotency-Key": str(uuid4())},
                       json={"decision_suggestion_id": data["decision_suggestion_id"], "title": data["suggested_title"],
                             "priority": data["suggested_priority"], "description": data["description"],
                             "recommended_actions": data["suggested_actions"], "safety_notes": data["safety_notes"]})


def test_draft_from_a_suggestion_with_an_outdated_photo_is_refused():
    """建議用的是 evidence-v2 的人工確認；照片之後重新辨識（v3、人工確認失效）：照舊建議建草稿要擋下（409），案件狀態不變。"""
    case_id = new_case()
    photo_id = m2_photo(case_id, review="confirm")
    suggestion = suggest_with_photo(case_id, photo_id)
    m2_reread(photo_id, case_id)
    response = draft_from(case_id, suggestion)
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "EVIDENCE_OUTDATED"
    assert store.require_case(case_id) == "PENDING_ANALYSIS"


def test_approval_with_an_outdated_photo_is_refused():
    """草稿建好之後照片又重新辨識：核准要擋下（409），工單還在等主管核准；照片沒變的話照常核准。"""
    case_id, same_case = new_case(), new_case()
    for case, change in ((case_id, True), (same_case, False)):
        photo_id = m2_photo(case, review="confirm")
        draft = draft_from(case, suggest_with_photo(case, photo_id))
        assert draft.status_code == 201, draft.text
        if change:
            m2_reread(photo_id, case)
        work_order = draft.json()["data"]
        approved = client.post(f"/api/v1/work-orders/{work_order['work_order_id']}/actions",
                               headers={"Idempotency-Key": str(uuid4())},
                               json={"action": "approve", "expected_version": work_order["version"]})
        if change:
            assert approved.status_code == 409 and approved.json()["error"]["code"] == "EVIDENCE_OUTDATED", approved.text
            assert store.require_case(case) == "PENDING_SUPERVISOR_APPROVAL"
        else:
            assert approved.status_code == 200, approved.text


def approve(work_order):
    return client.post(f"/api/v1/work-orders/{work_order['work_order_id']}/actions",
                       headers={"Idempotency-Key": str(uuid4())},
                       json={"action": "approve", "expected_version": work_order["version"]})


def versions_of(refs, record_id):
    """引用清單裡這筆紀錄的版本（照順序）。"""
    return [ref["version"] for ref in refs if ref["id"] == record_id]


def test_redraft_with_the_new_photo_version_can_be_approved():
    """
    照片在草稿之後重新辨識、人工再確認（v2 → v4）：舊草稿核准要擋（409）；主管退回補件、重新產生建議、重建同一張工單後，
    目前的草稿用 v4、可以核准。舊的 v2 不刪：證據引用照樣只追加，草稿歷史記著上一版用的是 v2。
    （組長 10/12 複查 #86：原本重建草稿時同一張照片已經記過就不記，新版本被丟掉，核准一直被擋）
    """
    case_id = new_case()
    photo_id = m2_photo(case_id, review="confirm")
    draft = draft_from(case_id, suggest_with_photo(case_id, photo_id))
    assert draft.status_code == 201, draft.text
    assert versions_of(draft.json()["data"]["current_evidence_refs"], photo_id) == ["evidence-v2"]
    m2_reread(photo_id, case_id)
    m2_confirm_latest(photo_id, case_id)
    old = draft.json()["data"]
    refused = approve(old)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "EVIDENCE_OUTDATED", refused.text

    sent_back = client.post(f"/api/v1/work-orders/{old['work_order_id']}/actions", headers={"Idempotency-Key": str(uuid4())},
                            json={"action": "request_more_information", "expected_version": old["version"],
                                  "note": "照片重新確認過，請重新產生建議"})
    assert sent_back.status_code == 200, sent_back.text
    store.set_case_state(case_id, "PENDING_ANALYSIS")  # 模擬 M1：報修者補交、再送出
    suggestion = suggest_with_photo(case_id, photo_id)
    assert versions_of(suggestion.json()["evidence"], photo_id) == ["evidence-v4"]
    redraft = draft_from(case_id, suggestion)
    assert redraft.status_code == 200, redraft.text
    data = redraft.json()["data"]
    assert data["work_order_id"] == old["work_order_id"]
    assert versions_of(data["current_evidence_refs"], photo_id) == ["evidence-v4"]
    assert versions_of(redraft.json()["evidence"], photo_id) == ["evidence-v2", "evidence-v4"]
    assert versions_of(data["draft_history"][-1]["current_evidence_refs"], photo_id) == ["evidence-v2"]

    approved = approve(data)
    assert approved.status_code == 200, approved.text
    assert store.require_case(case_id) == "APPROVED"


# ---------- M1 報修資料的版本（組長 10/12 複查 #86：報修者補交、再送出後 case_inputs 的 version 加一） ----------

def suggest_from(case_id, intake_id):
    act_as("supervisor_a")
    return client.post(f"/api/v1/cases/{case_id}/decision-suggestions",
                       json={"intake_id": intake_id, "fault_analysis_id": m3_analysis(case_id),
                             "knowledge_answer_id": m4_answer(case_id), "method": "rule_baseline"})


def assert_outdated_intake(response, case_id, state, action):
    """報修資料過期被擋：409 INTAKE_OUTDATED、講明是報修資料更新了，狀態不變，留安全紀錄。"""
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "INTAKE_OUTDATED" and "報修資料" in error["message"]
    assert store.require_case(case_id) == state
    last = audit.list_for_case(case_id)[-1]
    assert (last["action"], last["attempted_action"], last["reason"]) == ("security_rejection", action, "INTAKE_OUTDATED")


def test_draft_from_a_suggestion_with_an_outdated_intake_is_refused():
    """建議之後報修者補交、再送出（intake-v1 → v2）：照舊建議建草稿要擋，沒有建出工單。"""
    case_id = new_case()
    intake_id = m1_intake(case_id)
    suggestion = suggest_from(case_id, intake_id)
    assert versions_of(suggestion.json()["evidence"], intake_id) == ["intake-v1"]
    m1_resubmit(intake_id)
    assert_outdated_intake(draft_from(case_id, suggestion), case_id, "PENDING_ANALYSIS", "create_draft")
    assert client.get(f"/api/v1/cases/{case_id}/work-orders").json()["data"]["work_orders"] == []


def test_approval_with_an_outdated_intake_is_refused():
    """草稿建好之後報修資料又改過：核准要擋，工單還在等主管核准。"""
    case_id = new_case()
    intake_id = m1_intake(case_id)
    draft = draft_from(case_id, suggest_from(case_id, intake_id))
    assert draft.status_code == 201, draft.text
    m1_resubmit(intake_id)
    assert_outdated_intake(approve(draft.json()["data"]), case_id, "PENDING_SUPERVISOR_APPROVAL", "approve")


def test_redraft_with_the_new_intake_version_can_be_approved():
    """
    退回補件 → 報修者補交、再送出（v1 → v2）→ 拿舊建議重建要擋 → 重新產生建議、重建同一張工單 → 可以核准。
    舊的 v1 不刪：證據引用只追加，草稿歷史記著上一版用的是 v1。
    """
    case_id = new_case()
    intake_id = m1_intake(case_id)
    old_suggestion = suggest_from(case_id, intake_id)
    draft = draft_from(case_id, old_suggestion)
    assert draft.status_code == 201, draft.text
    old = draft.json()["data"]
    sent_back = client.post(f"/api/v1/work-orders/{old['work_order_id']}/actions", headers={"Idempotency-Key": str(uuid4())},
                            json={"action": "request_more_information", "expected_version": old["version"],
                                  "note": "請補充什麼時候開始"})
    assert sent_back.status_code == 200, sent_back.text
    m1_resubmit(intake_id)
    store.set_case_state(case_id, "PENDING_ANALYSIS")  # 模擬 M1：報修者補交、再送出
    assert_outdated_intake(draft_from(case_id, old_suggestion), case_id, "PENDING_ANALYSIS", "create_draft")

    redraft = draft_from(case_id, suggest_from(case_id, intake_id))
    assert redraft.status_code == 200, redraft.text
    data = redraft.json()["data"]
    assert data["work_order_id"] == old["work_order_id"]
    assert versions_of(data["current_evidence_refs"], intake_id) == ["intake-v2"]
    assert versions_of(redraft.json()["evidence"], intake_id) == ["intake-v1", "intake-v2"]
    assert versions_of(data["draft_history"][-1]["current_evidence_refs"], intake_id) == ["intake-v1"]
    approved = approve(data)
    assert approved.status_code == 200, approved.text
    assert store.require_case(case_id) == "APPROVED"
