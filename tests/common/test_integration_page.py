"""
整合頁｜測試（docs/06 第 9 節第 9 步；docs/08 第 3 週：整合頁顯示單一 case_id、時間線、各模組證據、人工核准與結案結果）

- /demo/cases：最近的案件清單，點進去看整合頁；/demo/cases/{case_id}：一個案件的整合頁
- 主管、稽核可以看；沒登入 401、其他角色 403；找不到的案件 404
- 整合頁有：案件摘要（含總處理時間）、M1～M5 各模組的輸出（還沒有資料的寫「還沒有資料」）、
  人工決策（誰、什麼時候、備註）、每個狀態停了多久、完整時間線（五個模組同一條稽核紀錄）和防竄改檢查

需要資料庫在跑（docker compose up -d）；用的是 _test 資料庫。
    pytest tests/common/test_integration_page.py -q
"""

import re
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import web
from app.common import case_state, db
from app.common.auth import DEMO_ACCOUNTS
from app.main import app
from app.modules.work_order.state_machine import RULES
from app.web import pages as web_pages

_browsers: dict[str, TestClient] = {}

COMPLETION = {"work_summary": "更換外氣風門致動器連桿", "checklist_results": [{"item": "隔離電源後才施工", "passed": True}],
              "attachments": [], "technician_note": "已連續測試三次開關"}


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


def new_case(state="PENDING_ANALYSIS"):
    """建立一個案件，模擬 M1 用報修者的身分建立的。"""
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state, reporter_id, site_code) VALUES (%s, %s, 'reporter_a', 'TY-PLANT-01')",
                     (case_id, state))
    return case_id


def key():
    return {"Idempotency-Key": str(uuid4())}


def closed_case():
    """用 M5 的 API 從建立草稿一路走到結案。回傳 (case_id, work_order_id)。"""
    case_id = new_case()
    supervisor, technician = as_user("supervisor_a"), as_user("technician_a")
    draft = supervisor.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key(),
                            json={"title": "檢查 RTU 外氣風門作動", "priority": "high"})
    assert draft.status_code == 201, draft.text
    work_order_id = draft.json()["data"]["work_order_id"]
    steps = [
        (supervisor, "approve", {"note": "已核對資料與文件引用"}),
        (supervisor, "assign", {"assignee_id": "technician_a"}),
        (technician, "start_work", {}),
        (technician, "submit_for_verification", {"completion": COMPLETION}),
        (supervisor, "verify_and_close", {"note": "現場確認正常",
                                          "verification_checklist": [{"item": "現場確認設備恢復正常", "passed": True}]}),
    ]
    for version, (browser, action, fields) in enumerate(steps, start=1):
        response = browser.post(f"/api/v1/work-orders/{work_order_id}/actions", headers=key(),
                                json={"action": action, "expected_version": version, **fields})
        assert response.status_code == 200, response.text
    return case_id, work_order_id


def page(case_id, account_id="supervisor_a"):
    return as_user(account_id).get(f"/demo/cases/{case_id}")


def section(html, section_id):
    """取出 <section id="..."> 這一段。"""
    start = html.index(f'id="{section_id}"')
    return html[start:html.index("</section>", start)]


def timeline_actions(html):
    return re.findall(r'data-audit-action="([a-z_]+)"', section(html, "timeline"))


# ---------- 誰可以看 ----------

def test_pages_are_on_the_main_app_and_in_the_nav():
    """整合頁接上主程式，也在上方導覽；主管、稽核可以看，沒登入 401，其他角色 403。"""
    assert {"label": "整合頁", "url": "/demo/cases"} in web.NAV_LINKS
    case_id = new_case()
    for url in ("/demo/cases", f"/demo/cases/{case_id}"):
        assert as_user().get(url).status_code == 401, url
        for account_id in ("technician_a", "reporter_a", "admin"):
            assert as_user(account_id).get(url).status_code == 403, (url, account_id)
        for account_id in ("supervisor_a", "auditor"):
            assert as_user(account_id).get(url).status_code == 200, (url, account_id)


def test_unknown_case_is_404():
    """找不到的案件（或編號的格式不對）：404，畫面上寫找不到。"""
    for case_id in (str(uuid4()), "not-a-case"):
        response = page(case_id)
        assert response.status_code == 404, case_id
        assert "找不到這個案件" in response.text


def test_case_list_links_to_each_case():
    """案件清單：最近的案件都列出來（狀態用中文），點進去就是那個案件的整合頁。"""
    waiting, closed = new_case(), new_case("CLOSED")
    html = as_user("supervisor_a").get("/demo/cases").text
    for case_id in (waiting, closed):
        assert f'href="/demo/cases/{case_id}"' in html
    assert "待分析" in html and "已結案" in html
    # 清單上方可以直接輸入案件編號，送出就跳到那個案件
    jump = as_user("supervisor_a").get("/demo/cases", params={"case_id": waiting}, follow_redirects=False)
    assert (jump.status_code, jump.headers["location"]) == (303, f"/demo/cases/{waiting}")


# ---------- 整合頁的內容 ----------

def test_closed_case_shows_the_whole_story():
    """走完的案件：摘要、時間線照順序、人工決策與備註、完工與結案結果、每個狀態停了多久、防竄改檢查通過。"""
    case_id, work_order_id = closed_case()
    html = page(case_id).text

    summary = section(html, "case-summary")
    assert case_id in summary and "已結案" in summary and "從建立到結案" in summary

    assert timeline_actions(html) == ["create_draft", "approve", "assign", "start_work", "submit_for_verification",
                                      "verify_and_close"]
    timeline = section(html, "timeline")
    assert "主管 A" in timeline and "技師 A" in timeline and "M5 工單流程" in timeline
    assert "防竄改檢查：通過" in timeline

    decisions = section(html, "human-decisions")
    assert "核准" in decisions and "已核對資料與文件引用" in decisions
    assert "驗證結案" in decisions and "現場確認正常" in decisions

    work_order = section(html, "module-m5")
    assert "檢查 RTU 外氣風門作動" in work_order and "更換外氣風門致動器連桿" in work_order
    assert f"/demo/supervisor/work-orders?work_order_id={work_order_id}" in work_order

    durations = section(html, "processing-times")
    for label in ("待分析", "待主管核准", "已核准（待指派）", "已指派", "作業中", "待驗證"):
        assert label in durations, label


def test_edit_reason_is_shown_with_the_decision():
    """主管修改草稿時寫的修改理由，也顯示在人工決策的備註。"""
    case_id = new_case()
    supervisor = as_user("supervisor_a")
    draft = supervisor.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key(),
                            json={"title": "檢查 RTU 外氣風門作動", "priority": "high"})
    edit = supervisor.patch(f"/api/v1/work-orders/{draft.json()['data']['work_order_id']}/draft", headers=key(),
                            json={"expected_version": 1, "title": "檢查 RTU 外氣風門作動與回授",
                                  "edit_reason": "補充檢查範圍"})
    assert edit.status_code == 200, edit.text
    decisions = section(page(case_id).text, "human-decisions")
    assert "修改草稿" in decisions and "補充檢查範圍" in decisions


def test_each_module_output_is_shown():
    """M1～M4 存進共用資料表的紀錄，顯示在各自那一區；還沒有資料的模組寫「還沒有資料」。摘要有 LINE 用的案件代碼。"""
    case_id, answer_id = new_case(), str(uuid4())
    with db.connect() as conn:
        conn.execute("UPDATE cases SET case_code = 'K7Q2M9' WHERE case_id = %s", (case_id,))
        conn.execute("INSERT INTO fault_analyses (fault_analysis_id, case_id, label, confidence, low_confidence, "
                     "model_version) VALUES (%s, %s, 'oa_damper_stuck', 0.87, false, 'rtu-fault-v1.0.0')",
                     (str(uuid4()), case_id))
        conn.execute("INSERT INTO knowledge_documents (document_id, title, document_version, sha256) "
                     "VALUES ('RT-SVD03N-EN', 'ReliaTel 手冊', 'rev-2024', 'def456')")
        conn.execute("INSERT INTO knowledge_answers (knowledge_answer_id, case_id, query, answer_status, refusal_reason, "
                     "model_version, index_version) VALUES (%s, %s, '外氣風門卡住，先檢查什麼？', 'conflicting_sources', "
                     "'兩份手冊寫的不一樣', 'gemma4:12b-it-q4_K_M', 'rtu-kb-v1.0.0')", (answer_id, case_id))
        conn.execute("INSERT INTO citations (citation_id, case_id, knowledge_answer_id, document_id, page, section) "
                     "VALUES (%s, %s, %s, 'RT-SVD03N-EN', 12, '外氣風門')", (str(uuid4()), case_id, answer_id))
    html = page(case_id).text
    assert "K7Q2M9" in section(html, "case-summary")
    assert "oa_damper_stuck" in section(html, "module-m3") and "0.87" in section(html, "module-m3")
    m4 = section(html, "module-m4")
    assert "RT-SVD03N-EN" in m4 and "外氣風門" in m4
    assert "文件互相衝突" in m4 and "兩份手冊寫的不一樣" in m4 and "rtu-kb-v1.0.0" in m4
    for module in ("module-m1", "module-m2", "module-m5"):
        assert "還沒有資料" in section(html, module), module


def test_every_state_machine_action_has_a_chinese_name():
    """狀態機的每個動作（含 M1 的 3 個），在時間線和人工決策都顯示中文名稱。"""
    missing = set(RULES) - set(web_pages.ACTION_LABELS)
    assert not missing, f"app/web/pages.py 的 ACTION_LABELS 少了：{sorted(missing)}"


def test_m1_transitions_show_on_the_timeline():
    """M1 透過共用介面改的狀態，也出現在時間線上（M1 的中文名稱、動作的中文名稱）。"""
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state, reporter_id, site_code) "
                     "VALUES (%s, 'INTAKE_DRAFT', 'reporter_a', 'TY-OFFICE-01')", (case_id,))
    for action, details in (("mark_information_missing", {"missing_fields": ["asset_id"]}),
                            ("supply_information", {}), ("submit_intake", {})):
        case_state.transition(case_id, action, DEMO_ACCOUNTS["reporter_a"], str(uuid4()), module="intake",
                              idempotency_key=str(uuid4()), **details)
    html = page(case_id).text
    assert timeline_actions(html) == ["mark_information_missing", "supply_information", "submit_intake"]
    timeline = section(html, "timeline")
    assert "M1 報修受理" in timeline
    assert "標記缺少資料" in timeline and "補交資料" in timeline and "送出報修" in timeline


def test_broken_audit_chain_is_flagged(monkeypatch):
    """防竄改檢查沒通過時，時間線上要寫出來。"""
    case_id, _ = closed_case()
    monkeypatch.setattr(web_pages.audit, "verify_chain", lambda events: False)
    assert "防竄改檢查：不通過" in section(page(case_id).text, "timeline")


# ---------- 處理時間 ----------

def at(text):
    return f"2026-09-26T{text}+00:00"


def test_time_spent_in_each_state():
    """每個狀態停了多久：從進入這個狀態到下一次轉移；結案之後不算；還沒結束的算到現在。"""
    transitions = [
        {"from_state": "PENDING_ANALYSIS", "to_state": "PENDING_SUPERVISOR_APPROVAL", "created_at": at("01:00:05")},
        {"from_state": "PENDING_SUPERVISOR_APPROVAL", "to_state": "APPROVED", "created_at": at("01:12:05")},
    ]
    now = datetime(2026, 9, 26, 2, 12, 5, tzinfo=timezone.utc)
    assert web_pages.state_durations(at("01:00:00"), transitions, now) == [
        {"state": "PENDING_ANALYSIS", "seconds": 5.0, "ongoing": False},
        {"state": "PENDING_SUPERVISOR_APPROVAL", "seconds": 720.0, "ongoing": False},
        {"state": "APPROVED", "seconds": 3600.0, "ongoing": True},
    ]
    closed = transitions + [{"from_state": "APPROVED", "to_state": "CLOSED", "created_at": at("01:30:05")}]
    assert web_pages.state_durations(at("01:00:00"), closed, now)[-1] == {
        "state": "APPROVED", "seconds": 1080.0, "ongoing": False}
    assert web_pages.state_durations(at("01:00:00"), [], now) == []  # 還沒有轉移：看不出一開始是什麼狀態


def test_durations_are_easy_to_read():
    """時間寫成「1 小時 2 分 5 秒」這種好讀的樣子。"""
    assert web_pages.format_duration(0.4) == "不到 1 秒"
    assert web_pages.format_duration(5) == "5 秒"
    assert web_pages.format_duration(725) == "12 分 5 秒"
    assert web_pages.format_duration(3725) == "1 小時 2 分 5 秒"


# ---------- 案件 AI 摘要（組長 2026-10-10 決定；只讀，不寫入資料庫） ----------

def fake_summary(lines):
    from app.common import llm

    def ask(system, prompt, schema):
        return llm.LLMResult(data={"lines": lines}, raw_output="", repaired=False, model_version="fake-model",
                             processing_ms=5)
    return ask


def test_ai_summary_shows_only_lines_backed_by_data(monkeypatch):
    """按「產生 AI 摘要」：留下的句子帶來源標籤；引用了沒有資料的模組（這個案件沒有照片）的句子不顯示。"""
    from app.web import ai_summary

    case_id, _ = closed_case()
    monkeypatch.setattr(ai_summary, "ask_model", fake_summary([
        {"text": "工單已由主管驗證結案。", "sources": ["m5", "case"]},
        {"text": "照片顯示警報 E23。", "sources": ["m2"]},
    ]))
    response = as_user("supervisor_a").post(f"/demo/cases/{case_id}/ai-summary")
    assert response.status_code == 200
    block = section(response.text, "ai-summary")
    assert "工單已由主管驗證結案。" in block and "M5 工單" in block
    assert "照片顯示警報 E23" not in block and "有 1 句" in block
    assert "fake-model" in block
    assert "M1 報修受理" in response.text   # 其他區塊照樣在


def test_ai_summary_is_for_supervisors_and_auditors_only(monkeypatch):
    from app.web import ai_summary

    case_id, _ = closed_case()
    monkeypatch.setattr(ai_summary, "ask_model", fake_summary([{"text": "x", "sources": ["case"]}]))
    assert as_user("technician_a").post(f"/demo/cases/{case_id}/ai-summary").status_code == 403
    assert as_user().post(f"/demo/cases/{case_id}/ai-summary").status_code == 401
    assert as_user("auditor_a").post(f"/demo/cases/{case_id}/ai-summary").status_code == 200
    assert as_user("supervisor_a").post(f"/demo/cases/{uuid4()}/ai-summary").status_code == 404


def test_ai_summary_when_the_model_is_off(monkeypatch):
    """模型沒開：整合頁照樣顯示，只在摘要那一段寫「AI 未啟動」。"""
    from app.common import llm
    from app.web import ai_summary

    case_id, _ = closed_case()

    def off(system, prompt, schema):
        raise llm.LLMUnavailable("連不上本機的 Ollama", code="LLM_UNAVAILABLE")
    monkeypatch.setattr(ai_summary, "ask_model", off)
    response = as_user("supervisor_a").post(f"/demo/cases/{case_id}/ai-summary")
    assert response.status_code == 200
    assert "AI 未啟動" in section(response.text, "ai-summary") and "M5 工單流程" in response.text
