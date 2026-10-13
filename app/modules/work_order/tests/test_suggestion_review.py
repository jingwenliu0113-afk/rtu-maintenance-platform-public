"""
M5 主管逐案審核（組長 10/12、10/13）：組長當主管，用同一套判準審規則版和 AI 版的建議，記下真的改了哪些欄位和理由。

- 一份建議審一次：主管送出審完的五個欄位（標題、優先級、說明、建議處置、安全提醒），改了哪些欄位由伺服器比對算出，
  不靠前端或 AI 填；改了的欄位每一個都要寫理由；都沒改要明講「不用改」，沒改也留紀錄。
- 只有主管（真人帳號）能送：系統帳號（AI）、技師、報修者一律 403——不能由 AI 代填人工修改結果。
- 紀錄只能新增，不能修改或刪除。
- 重送安全（docs/05 第 5.1 節，跟 M5 其他會改資料的 API 一樣）：一定要帶 Idempotency-Key；同一個 key、同樣內容重送，
  回傳第一次成功的結果、不多存一筆；同一個 key 換了內容回 409 IDEMPOTENCY_KEY_REUSED。
- 審核頁不透露哪一份是 AI：每案兩份叫「草稿 A／B」，順序依案件固定但各案不同；兩份同一套判準。
- 統計審完才揭曉方法：還有沒審的就只給進度（已審幾份／共幾份），不分方法、也不能另存；全部審完才列
  各方法計畫幾份、審了幾份、改了幾個欄位、修改比例、各欄位改了幾次、理由（組長 #96：審到一半就分方法列，會透露 A／B 是誰）。
"""

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.common import db
from app.main import app
from app.modules.work_order import real_compare, review
from app.modules.work_order.tests.conftest import agree, m1_intake, m3_analysis, m4_answer

FIELDS = ("title", "priority", "description", "recommended_actions", "safety_notes")


def login(account_id):
    browser = TestClient(app)
    assert browser.post("/api/v1/demo/session", json={"account_id": account_id}).status_code == 200
    return browser


def key():
    return {"Idempotency-Key": str(uuid4())}


@pytest.fixture
def two_suggestions(use_test_database, fake_model):
    """一個案件、真的三筆上游紀錄，規則版和 AI 版（假模型照規則回答）各產生一份建議。"""
    fake_model(agree)
    case_id = str(uuid4())
    from app.modules.work_order import store
    store.set_case_state(case_id, "PENDING_ANALYSIS")
    records = {"intake_id": m1_intake(case_id), "fault_analysis_id": m3_analysis(case_id),
               "knowledge_answer_id": m4_answer(case_id), "evidence_ids": []}
    supervisor = login("supervisor_a")
    made = {}
    for method in ("rule_baseline", "llm"):
        response = supervisor.post(f"/api/v1/cases/{case_id}/decision-suggestions", json={**records, "method": method})
        assert response.status_code == 200, response.text
        made[method] = {**response.json()["data"], "evidence": response.json()["evidence"]}
    return case_id, made, supervisor


def fields_of(suggestion):
    """審核表單一開始的值：就是建議的內容。"""
    return {"title": suggestion["suggested_title"], "priority": suggestion["suggested_priority"],
            "description": suggestion["description"], "recommended_actions": suggestion["suggested_actions"],
            "safety_notes": suggestion["safety_notes"]}


def review_url(case_id, suggestion):
    return f"/api/v1/cases/{case_id}/decision-suggestions/{suggestion['decision_suggestion_id']}/reviews"


# ---------- 送出審核 ----------

def test_changed_fields_are_worked_out_by_the_server_with_reasons(two_suggestions):
    """主管改了標題和處置：伺服器比對出改了這兩個欄位，存下改後的內容和理由、審核的人。"""
    case_id, made, supervisor = two_suggestions
    rule = made["rule_baseline"]
    fields = {**fields_of(rule), "title": "檢查外氣風門致動器與連桿",
              "recommended_actions": rule["suggested_actions"] + ["確認風門回授訊號"]}
    response = supervisor.post(review_url(case_id, rule), headers=key(), json={
        "fields": fields, "reasons": {"title": "原標題太籠統", "recommended_actions": "少了回授檢查", "priority": "（沒改）"}})
    assert response.status_code == 201, response.text
    data = response.json()["data"]
    assert data["changed_fields"] == ["title", "recommended_actions"]
    assert data["reasons"] == {"title": "原標題太籠統", "recommended_actions": "少了回授檢查"}   # 沒改的欄位不記理由
    assert data["reviewer_id"] == "supervisor_a"
    assert data["edited"] == {"title": "檢查外氣風門致動器與連桿", "recommended_actions": fields["recommended_actions"]}


def test_whitespace_and_line_endings_are_not_changes(two_suggestions):
    """表單送回來多了空白或換行格式不同，不算修改（主管沒動就是沒改）。"""
    case_id, made, supervisor = two_suggestions
    rule = made["rule_baseline"]
    fields = {**fields_of(rule), "title": f"  {rule['suggested_title']} ",
              "description": rule["description"].replace("\n", "\r\n") + "\n"}
    response = supervisor.post(review_url(case_id, rule), headers=key(),
                               json={"fields": fields, "no_change_confirmed": True})
    assert response.status_code == 201, response.text
    assert response.json()["data"]["changed_fields"] == []


def test_a_changed_field_needs_a_reason(two_suggestions):
    case_id, made, supervisor = two_suggestions
    ai = made["llm"]
    response = supervisor.post(review_url(case_id, ai), headers=key(),
                               json={"fields": {**fields_of(ai), "priority": "critical"}, "reasons": {"priority": " "}})
    assert response.status_code == 400, response.text
    problems = response.json()["error"]["details"]["fields"]
    assert {"field": "body.reasons.priority", "problem": "required"} in problems


def test_no_change_must_be_confirmed_and_is_recorded(two_suggestions):
    """都沒改：要明講「不用改」才存（沒改也留紀錄，changed_fields 是空的）；沒勾就 400。"""
    case_id, made, supervisor = two_suggestions
    ai = made["llm"]
    refused = supervisor.post(review_url(case_id, ai), headers=key(), json={"fields": fields_of(ai)})
    assert refused.status_code == 400
    assert refused.json()["error"]["details"]["fields"] == [{"field": "body.no_change_confirmed", "problem": "required"}]
    saved = supervisor.post(review_url(case_id, ai), headers=key(),
                            json={"fields": fields_of(ai), "no_change_confirmed": True, "note": "內容正確"})
    assert saved.status_code == 201, saved.text
    assert (saved.json()["data"]["changed_fields"], saved.json()["data"]["note"]) == ([], "內容正確")


def test_a_review_needs_an_idempotency_key(two_suggestions):
    """沒帶 Idempotency-Key 回 400（跟 M5 其他會改資料的 API 一樣），也沒存任何紀錄。"""
    case_id, made, supervisor = two_suggestions
    response = supervisor.post(review_url(case_id, made["llm"]),
                               json={"fields": fields_of(made["llm"]), "no_change_confirmed": True})
    assert response.status_code == 400, response.text
    assert {"field": "header.Idempotency-Key", "problem": "missing"} in response.json()["error"]["details"]["fields"]
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM suggestion_reviews").fetchone()[0] == 0


def test_resending_with_the_same_key_returns_the_first_result(two_suggestions):
    """網路斷掉重送（同一個 key、同樣內容）：回傳第一次成功的結果，不會回「已經審過」，也不多存一筆。"""
    case_id, made, supervisor = two_suggestions
    rule = made["rule_baseline"]
    body = {"fields": {**fields_of(rule), "title": "新標題"}, "reasons": {"title": "太籠統"}}
    same = key()
    first = supervisor.post(review_url(case_id, rule), headers=same, json=body)
    again = supervisor.post(review_url(case_id, rule), headers=same, json=body)
    assert (first.status_code, again.status_code) == (201, 201), again.text
    assert again.json()["data"] == first.json()["data"]
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM suggestion_reviews").fetchone()[0] == 1


def test_the_same_key_with_a_different_body_is_refused(two_suggestions):
    """同一個 key 換了內容：409 IDEMPOTENCY_KEY_REUSED，第一次存的那筆不變。"""
    case_id, made, supervisor = two_suggestions
    ai = made["llm"]
    same = key()
    first = supervisor.post(review_url(case_id, ai), headers=same, json={"fields": fields_of(ai), "no_change_confirmed": True})
    assert first.status_code == 201, first.text
    changed = supervisor.post(review_url(case_id, ai), headers=same, json={
        "fields": {**fields_of(ai), "title": "新標題"}, "reasons": {"title": "太籠統"}})
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert review.reviews_for([ai["decision_suggestion_id"]])[ai["decision_suggestion_id"]]["changed_fields"] == []


def test_a_refused_review_does_not_use_up_the_key(two_suggestions):
    """審核頁的 key 每次打開頁面才換：第一次送出被擋（少了理由），補好再用同一個 key 送，要能存。"""
    case_id, made, supervisor = two_suggestions
    ai = made["llm"]
    same = key()
    fields = {**fields_of(ai), "title": "新標題"}
    assert supervisor.post(review_url(case_id, ai), headers=same, json={"fields": fields}).status_code == 400
    fixed = supervisor.post(review_url(case_id, ai), headers=same, json={"fields": fields, "reasons": {"title": "太籠統"}})
    assert fixed.status_code == 201, fixed.text


def test_each_suggestion_is_reviewed_once(two_suggestions):
    case_id, made, supervisor = two_suggestions
    ai = made["llm"]
    body = {"fields": fields_of(ai), "no_change_confirmed": True}
    assert supervisor.post(review_url(case_id, ai), headers=key(), json=body).status_code == 201
    again = supervisor.post(review_url(case_id, ai), headers=key(), json=body)
    assert again.status_code == 409 and again.json()["error"]["code"] == "ALREADY_REVIEWED"


@pytest.mark.parametrize("account_id", ["system_agent", "technician_a", "reporter_a"])
def test_only_a_human_supervisor_can_review(two_suggestions, account_id):
    """系統帳號（AI）、技師、報修者都不能送審核結果：人工修改結果不能由 AI 代填。"""
    case_id, made, _ = two_suggestions
    browser = login(account_id) if account_id != "system_agent" else None
    if browser is None:
        from app.common.auth import SYSTEM_AGENT, current_actor
        app.dependency_overrides[current_actor] = lambda: SYSTEM_AGENT
        browser = TestClient(app)
    try:
        response = browser.post(review_url(case_id, made["llm"]), headers=key(),
                                json={"fields": fields_of(made["llm"]), "no_change_confirmed": True})
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 403, response.text
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM suggestion_reviews").fetchone()[0] == 0


def test_a_suggestion_of_another_case_is_not_found(two_suggestions):
    case_id, made, supervisor = two_suggestions
    other = str(uuid4())
    response = supervisor.post(review_url(other, made["llm"]), headers=key(),
                               json={"fields": fields_of(made["llm"]), "no_change_confirmed": True})
    assert response.status_code == 404


def test_review_records_cannot_be_changed_or_deleted(two_suggestions):
    case_id, made, supervisor = two_suggestions
    supervisor.post(review_url(case_id, made["llm"]), headers=key(),
                    json={"fields": fields_of(made["llm"]), "no_change_confirmed": True})
    for statement in ("UPDATE suggestion_reviews SET reviewer_id = 'someone'", "DELETE FROM suggestion_reviews"):
        with pytest.raises(Exception, match="只能新增"):
            with db.connect() as conn:
                conn.execute(statement)


# ---------- 審核頁 ----------

def write_run(tmp_path, case_id, made):
    """一份假的開發試跑結果（格式跟 real_compare 的結果檔一樣，只放審核頁要用的欄位）。"""
    run = {"split": "development", "prompt_version": "test", "cases": [{
        "comparison_case_id": "M5-REAL-DEV-01", "condition": "oa_damper_stuck",
        "upstream": {"case_id": case_id, "m1_fields": {"symptom_summary": "出風口的風是熱的", "asset_id": "RTU-03"},
                     "m3": {"label": "oa_damper_stuck", "confidence": 0.87, "low_confidence": False},
                     "knowledge_answer_id": next(ref["id"] for ref in made["llm"]["evidence"]
                                                 if ref["record_type"] == "knowledge_answer"),
                     "m4_query": "風門卡住要檢查什麼",
                     "m4": {"answer_status": "grounded"}},
        "results": {method: {"decision_suggestion_id": suggestion["decision_suggestion_id"], "method": method}
                    for method, suggestion in made.items()}}]}
    path = tmp_path / "20261014T000000Z_real_development.json"
    path.write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")
    return path


def test_the_review_page_is_for_supervisors_only(use_test_database):
    page = login("technician_a").get("/demo/supervisor/suggestion-reviews")
    assert page.status_code == 403


def test_the_review_page_shows_both_drafts_without_saying_which_is_ai(two_suggestions, tmp_path, monkeypatch):
    """兩份草稿叫 A／B、同一套判準；頁面不出現方法名稱；審過的那份顯示已審。"""
    case_id, made, supervisor = two_suggestions
    monkeypatch.setattr(real_compare, "OUTPUT_DIR", tmp_path)
    write_run(tmp_path, case_id, made)
    page = supervisor.get("/demo/supervisor/suggestion-reviews")
    assert page.status_code == 200
    text = page.text.split('id="review-main"', 1)[1]   # 只看審核區（共用的頁首頁尾不算）
    assert "草稿 A" in text and "草稿 B" in text and review.CRITERIA[0] in text
    for revealing in ("rule_baseline", "llm", "規則版", "AI 版", "Gemma", "fallback", "固定模板"):
        assert revealing not in text, revealing
    assert "已審 0／2" in text
    first, _ = review.blind_order(case_id)
    supervisor.post(review_url(case_id, made[first]), headers=key(),
                    json={"fields": fields_of(made[first]), "no_change_confirmed": True})
    assert "已審 1／2" in supervisor.get("/demo/supervisor/suggestion-reviews").text


def test_blind_order_is_fixed_per_case_but_not_always_the_same():
    orders = {review.blind_order(str(uuid4())) for _ in range(40)}
    assert orders == {("rule_baseline", "llm"), ("llm", "rule_baseline")}
    case_id = str(uuid4())
    assert review.blind_order(case_id) == review.blind_order(case_id)


# ---------- 統計（審完才揭曉方法） ----------

def test_summary_only_shows_progress_until_every_draft_is_reviewed(two_suggestions, tmp_path):
    """還有沒審的：只給進度（已審幾份／共幾份），不分方法、不列沒審的是哪幾份，看不出 A／B 哪份是 AI。"""
    case_id, made, supervisor = two_suggestions
    first, _ = review.blind_order(case_id)
    supervisor.post(review_url(case_id, made[first]), headers=key(), json={
        "fields": {**fields_of(made[first]), "title": "新標題"}, "reasons": {"title": "太籠統"}})
    run = json.loads(write_run(tmp_path, case_id, made).read_text(encoding="utf-8"))
    summary = review.summarize(run)
    assert (summary["complete"], summary["reviewed"], summary["total"]) == (False, 1, 2)
    assert "methods" not in summary
    text = json.dumps(summary, ensure_ascii=False)
    for revealing in ("rule_baseline", "llm", "M5-REAL-DEV-01", made[first]["decision_suggestion_id"], "太籠統"):
        assert revealing not in text, revealing


def test_summary_reveals_methods_once_every_draft_is_reviewed(two_suggestions, tmp_path):
    """全部審完才揭曉：每個方法計畫幾份、審了幾份；修改比例＝改了的欄位數 ÷（審了的份數 × 5）；理由照列。"""
    case_id, made, supervisor = two_suggestions
    rule, ai = made["rule_baseline"], made["llm"]
    supervisor.post(review_url(case_id, rule), headers=key(), json={
        "fields": {**fields_of(rule), "title": "新標題"}, "reasons": {"title": "太籠統"}})
    supervisor.post(review_url(case_id, ai), headers=key(), json={"fields": fields_of(ai), "no_change_confirmed": True})
    run = json.loads(write_run(tmp_path, case_id, made).read_text(encoding="utf-8"))
    summary = review.summarize(run)
    assert (summary["complete"], summary["reviewed"], summary["total"]) == (True, 2, 2)
    assert summary["methods"]["rule_baseline"] == {
        "planned": 1, "reviewed": 1, "not_reviewed": [], "changed_fields": 1, "edit_ratio": round(1 / 5, 3),
        "no_change": 0, "by_field": {"title": 1}, "reasons": [{"case": "M5-REAL-DEV-01", "field": "title", "reason": "太籠統"}]}
    assert summary["methods"]["llm"] == {
        "planned": 1, "reviewed": 1, "not_reviewed": [], "changed_fields": 0, "edit_ratio": 0.0,
        "no_change": 1, "by_field": {}, "reasons": []}
    assert summary["reviewers"] == ["supervisor_a"]


def test_the_summary_command_cannot_save_or_reveal_before_every_draft_is_reviewed(two_suggestions, tmp_path,
                                                                                 monkeypatch, capsys):
    """統計指令：沒審完只印進度、不能另存（--write 不存檔、結束代碼 1）；審完才印各方法、才能另存。"""
    case_id, made, supervisor = two_suggestions
    monkeypatch.setattr(real_compare, "OUTPUT_DIR", tmp_path)
    path = write_run(tmp_path, case_id, made)
    saved = path.with_name(path.stem + "_reviews.json")
    first, second = review.blind_order(case_id)
    supervisor.post(review_url(case_id, made[first]), headers=key(),
                    json={"fields": fields_of(made[first]), "no_change_confirmed": True})
    assert review.main([]) == 0
    assert review.main(["--write"]) == 1
    out = capsys.readouterr()
    assert "已審 1／2" in out.out and not saved.exists()
    assert "rule_baseline" not in out.out + out.err and "llm" not in out.out + out.err
    supervisor.post(review_url(case_id, made[second]), headers=key(),
                    json={"fields": fields_of(made[second]), "no_change_confirmed": True})
    assert review.main(["--write"]) == 0
    assert "rule_baseline" in capsys.readouterr().out and saved.exists()
    assert json.loads(saved.read_text(encoding="utf-8"))["complete"] is True
