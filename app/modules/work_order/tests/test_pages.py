"""
M5 工單流程｜第 6 步：主管頁和技師頁（docs/05 第 8 節）

- 主管頁 /demo/supervisor/work-orders：待核准佇列、案件摘要、上游證據版本、警告、原始草稿與人工修改的差異、
  核准與拒絕分開（核准前有確認畫面）、指派、驗證結案、退回、完整稽核時間線（可篩選操作人、動作、模型／備援）
- 技師頁 /demo/technician/work-orders：只顯示指派給登入技師的工單；開始作業、檢查清單、處理紀錄、附件、送交驗證；
  沒有結案按鈕，就算直接呼叫 API 結案也會被伺服器擋下
- 畫面上出現哪些按鈕，照狀態機（state_machine.RULES）決定，跟伺服器用同一份規則
- 按鈕都是呼叫 API：帶 Idempotency-Key 和 expected_version，連點只算一次，舊的頁面蓋不掉別人剛做的修改
- 登入用真的 Demo 帳號切換（跟頁面上的帳號切換一樣），不用測試專用的假身分

需要資料庫在跑（docker compose up -d）；測試用的是另一個 _test 資料庫，不會動到展示資料。

在本機執行（在 rtu-maintenance-platform 資料夾裡）：
    pytest app/modules/work_order/tests/test_pages.py -q
"""

import re
from html.parser import HTMLParser
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common import llm
from app.common.auth import install_demo_login
from app.common.auth import router as demo_login_router
from app.common.errors import register_error_handlers
from app.modules.work_order import agent, demo, store, upstream
from app.modules.work_order.pages import pages
from app.modules.work_order.router import router
from app.modules.work_order.state_machine import RULES
from app.modules.work_order.tests.conftest import agree, m1_intake, m3_analysis, m4_answer, own_record

# 只掛 M5（API＋頁面）和 Demo 登入的小 app
m5_app = FastAPI()
register_error_handlers(m5_app)
install_demo_login(m5_app)
m5_app.include_router(demo_login_router)
m5_app.include_router(router)
m5_app.include_router(pages)

SUPERVISOR_PAGE = "/demo/supervisor/work-orders"
TECHNICIAN_PAGE = "/demo/technician/work-orders"

DRAFT = {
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
COMPLETION = {
    "work_summary": "更換外氣風門致動器連桿",
    "checklist_results": [{"item": "隔離電源後才施工", "passed": True}],
    "attachments": [],
    "technician_note": "已連續測試三次開關",
}
FIELDS = {
    "reject": {"note": "現場已自行排除，不需要派工"},
    "submit_for_verification": {"completion": COMPLETION},
    "verify_and_close": {"note": "現場確認正常", "verification_checklist": [{"item": "風門開關正常", "passed": True}]},
}
# 正常流程：(動作, 誰做)；technician 代表被指派的那位技師
HAPPY_PATH = [
    ("approve", "supervisor_a"),
    ("assign", "supervisor_a"),
    ("start_work", "technician"),
    ("submit_for_verification", "technician"),
    ("verify_and_close", "supervisor_a"),
]

_browsers: dict[str, TestClient] = {}


@pytest.fixture(autouse=True)
def clean_start(use_test_database):
    """每個測試都從空的測試資料庫開始，每個帳號重新登入。"""
    upstream.reset()
    _browsers.clear()


# ---------- 小工具 ----------

def as_user(account_id=None):
    """開一個「瀏覽器」；有給帳號就用真的 Demo 登入。同一個測試裡，同一個帳號共用一個瀏覽器。"""
    if account_id is None:
        return TestClient(m5_app)
    if account_id not in _browsers:
        browser = TestClient(m5_app)
        assert browser.post("/api/v1/demo/session", json={"account_id": account_id}).status_code == 200
        _browsers[account_id] = browser
    return _browsers[account_id]


def key():
    return {"Idempotency-Key": str(uuid4())}


def new_case(state="PENDING_ANALYSIS"):
    """建立一個測試案件。模擬 M1 已經把案件送到指定的狀態。"""
    case_id = str(uuid4())
    store.set_case_state(case_id, state)
    return case_id


def act(work_order_id, action, account_id, version, **fields):
    """直接呼叫 API 做一個動作（不經過頁面）。"""
    return as_user(account_id).post(f"/api/v1/work-orders/{work_order_id}/actions",
                                    json={"action": action, "expected_version": version, **fields}, headers=key())


def work_order_in(state, title=DRAFT["title"], technician="technician_a"):
    """照正常流程，做出一張停在指定狀態的工單。回傳 (case_id, work_order_id, 目前版本)。"""
    case_id = new_case()
    response = as_user("supervisor_a").post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key(),
                                            json={**DRAFT, "title": title, "evidence_refs": [own_record(case_id)]})
    assert response.status_code == 201, response.text
    data = response.json()["data"]
    work_order_id, version, current = data["work_order_id"], data["version"], data["case_state"]
    path = [("reject", "supervisor_a")] if state == "REJECTED" else HAPPY_PATH
    for action, account_id in path:
        if current == state:
            break
        account_id = technician if account_id == "technician" else account_id
        fields = {"assignee_id": technician} if action == "assign" else FIELDS.get(action, {})
        response = act(work_order_id, action, account_id, version, **fields)
        assert response.status_code == 200, response.text
        version, current = response.json()["data"]["version"], response.json()["data"]["case_state"]
    assert current == state
    return case_id, work_order_id, version


def detail(work_order_id, account_id="supervisor_a", **params):
    """主管頁上，點開一張工單。"""
    return as_user(account_id).get(SUPERVISOR_PAGE, params={"work_order_id": work_order_id, **params})


def audit_actions(work_order_id):
    events = as_user("auditor").get(f"/api/v1/work-orders/{work_order_id}/audit-events").json()["data"]["audit_events"]
    return [event["action"] for event in events]


class PageParser(HTMLParser):
    """把頁面上的 API 表單和按鈕找出來（測試用）。"""

    def __init__(self):
        super().__init__()
        self.forms, self.buttons = [], []
        self._form = self._select = self._checklist = self._button = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag == "button" or (tag == "a" and "btn" in classes):
            self._button = ""
        if tag == "form" and "api-form" in classes:
            self._form = {"attrs": attrs, "hidden": {}, "fields": [], "options": {}, "checklists": {}}
            self.forms.append(self._form)
        if self._form is None:
            return
        if tag == "input" and attrs.get("type") == "hidden":
            self._form["hidden"][attrs["name"]] = attrs.get("value", "")
        elif tag == "input" and attrs.get("type") == "checkbox" and self._checklist is not None:
            self._checklist.append(attrs.get("data-item"))
        elif tag in ("input", "textarea", "select") and attrs.get("name"):
            self._form["fields"].append(attrs["name"])
            if tag == "select":
                self._select = self._form["options"].setdefault(attrs["name"], [])
        elif tag == "option" and self._select is not None:
            self._select.append(attrs.get("value"))
        elif tag == "fieldset" and attrs.get("data-checklist"):
            self._checklist = self._form["checklists"].setdefault(attrs["data-checklist"], [])

    def handle_endtag(self, tag):
        if tag == "form":
            self._form = None
        elif tag == "select":
            self._select = None
        elif tag == "fieldset":
            self._checklist = None
        elif tag in ("button", "a") and self._button is not None:
            self.buttons.append(self._button.strip())
            self._button = None

    def handle_data(self, data):
        if self._button is not None:
            self._button += data


def parse(html):
    parser = PageParser()
    parser.feed(html)
    return parser


def forms(html):
    return parse(html).forms


def form_for(page_forms, action):
    """找出做這個動作的表單；PATCH 代表修改草稿的表單。"""
    found = [form for form in page_forms
             if form["hidden"].get("action") == action
             or (action == "edit_draft" and form["attrs"].get("data-method") == "PATCH")]
    assert len(found) == 1, f"頁面上應該剛好有一個 {action} 的表單，找到 {len(found)} 個"
    return found[0]


def page_actions(html):
    """頁面上做得到的動作：每個 API 表單，加上「核准…」確認連結。"""
    found = {"edit_draft" if form["attrs"].get("data-method") == "PATCH" else form["hidden"].get("action")
             for form in forms(html)}
    if 'data-confirm="approve"' in html:
        found.add("approve")
    return found


def expected_actions(state, role):
    """狀態機允許這個角色在這個狀態做的動作（建立草稿不在頁面上做）。"""
    return {action for action, (required_state, _, roles) in RULES.items()
            if required_state == state and role in roles} - {"create_draft"}


def submit(browser, form, **fields):
    """照頁面上表單的設定送出（跟 demo.js 做的一樣）：網址、方法、Idempotency-Key、隱藏欄位，再加上填的欄位。"""
    body = dict(form["hidden"])
    if "expected_version" in body:
        body["expected_version"] = int(body["expected_version"])
    body.update(fields)
    return browser.request(form["attrs"]["data-method"], form["attrs"]["data-url"], json=body,
                           headers={"Idempotency-Key": form["attrs"]["data-key"]})


def state_after(response):
    assert response.status_code == 200, response.text
    return response.json()["data"]["case_state"]


def section(html, section_id):
    """取出 <section id="..."> 這一段。"""
    start = html.index(f'id="{section_id}"')
    return html[start:html.index("</section>", start)]


def queue(html, name):
    """取出主管頁左邊的某一個佇列。"""
    start = html.index(f'data-queue="{name}"')
    return html[start:html.index("</section>", start)]


def timeline_rows(html):
    """稽核時間線的每一列：(動作, 操作人)。"""
    return re.findall(r'<tr data-audit-action="([^"]+)" data-audit-actor="([^"]+)"', section(html, "audit-timeline"))


# ---------- 登入與角色 ----------

def test_pages_need_login():
    """沒登入：兩個頁面都回 401，請先登入。"""
    for url in (SUPERVISOR_PAGE, TECHNICIAN_PAGE):
        response = as_user().get(url)
        assert response.status_code == 401, url
        assert response.headers["content-type"].startswith("text/html")
        assert "請先登入" in response.text


def test_each_page_is_only_for_its_role():
    """主管頁只給主管、技師頁只給技師；其他角色回 403，看不到任何工單內容。"""
    work_order_in("ASSIGNED", title="只有對的角色看得到")
    for account_id in ("technician_a", "reporter_a", "auditor", "admin"):
        response = as_user(account_id).get(SUPERVISOR_PAGE)
        assert response.status_code == 403, account_id
        assert "只有對的角色看得到" not in response.text
    for account_id in ("supervisor_a", "reporter_a", "auditor", "admin"):
        response = as_user(account_id).get(TECHNICIAN_PAGE)
        assert response.status_code == 403, account_id
        assert "只有對的角色看得到" not in response.text


def test_main_app_has_both_pages_outside_the_api_docs():
    """主程式已經接上兩個頁面；頁面不是 API，不出現在 API 文件裡（docs/06 第 2.1 節）。"""
    from app.main import app  # 只有這個測試需要主程式

    client = TestClient(app)
    for url in (SUPERVISOR_PAGE, TECHNICIAN_PAGE):
        assert client.get(url).status_code == 401, url
        assert url not in app.openapi()["paths"]


# ---------- 主管頁 ----------

def test_supervisor_queues_group_work_orders_by_state():
    """主管頁左邊依狀態分成幾個佇列，最上面是待核准。"""
    titles = {
        "pending_approval": ("PENDING_SUPERVISOR_APPROVAL", "工單：等主管核准"),
        "to_assign": ("APPROVED", "工單：等指派"),
        "in_progress": ("IN_PROGRESS", "工單：作業中"),
        "to_verify": ("PENDING_VERIFICATION", "工單：等驗證"),
        "finished": ("CLOSED", "工單：已結案"),
    }
    for state, title in titles.values():
        work_order_in(state, title=title)
    html = as_user("supervisor_a").get(SUPERVISOR_PAGE).text
    for name, (_, title) in titles.items():
        assert title in queue(html, name), name
        others = [other for other, (_, other_title) in titles.items() if other != name]
        assert all(title not in queue(html, other) for other in others), name
    assert html.index('data-queue="pending_approval"') < html.index('data-queue="to_assign"')


def test_supervisor_sees_summary_evidence_versions_and_warnings():
    """點開一張工單：案件摘要、誰產生的草稿、上游證據版本；上游信心不足或缺資料的警告要醒目（docs/05 第 8、10 節）。"""
    work_order = demo.create_sample("needs_review")
    html = detail(work_order["work_order_id"]).text

    summary = section(html, "work-order-summary")
    assert work_order["title"] in summary and work_order["case_id"] in summary
    assert "系統 Agent" in summary  # 草稿是系統產生的
    assert "待主管核准" in summary

    warnings = section(html, "warnings")
    assert work_order["warnings"]
    assert all(warning in warnings for warning in work_order["warnings"])
    assert "警告" in queue(html, "pending_approval")  # 佇列上也看得到有警告

    evidence = section(html, "evidence-versions")
    for ref in work_order["evidence_refs"]:
        assert ref["version"] in evidence and ref["id"][:8] in evidence


def test_supervisor_sees_diff_between_original_draft_and_edits():
    """原始草稿（系統建議）和主管修改後的內容並排比較；修改原因看得到（docs/05 第 8、10 節）。"""
    work_order = demo.create_sample("normal")
    work_order_id = work_order["work_order_id"]
    html = detail(work_order_id).text
    assert "還沒有人工修改" in section(html, "draft-diff")

    edit = form_for(forms(html), "edit_draft")
    assert {"title", "priority", "description", "recommended_actions", "safety_notes", "edit_reason"} <= set(edit["fields"])
    response = submit(as_user("supervisor_a"), edit, title="檢查外氣風門與回授線路", edit_reason="現場回報回授線路鬆脫")
    assert response.status_code == 200, response.text

    html = detail(work_order_id).text
    diff = section(html, "draft-diff")
    assert work_order["title"] in diff and "檢查外氣風門與回授線路" in diff
    assert "現場回報回授線路鬆脫" in html


def test_approve_needs_a_confirmation_step_and_reject_is_separate():
    """核准前要先看確認畫面；拒絕是另一個表單，理由必填（docs/05 第 8 節）。"""
    _, work_order_id, _ = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    html = detail(work_order_id).text
    assert "approve" not in {form["hidden"].get("action") for form in forms(html)}  # 還沒確認，不能直接核准
    assert 'data-confirm="approve"' in html
    assert "confirm=approve#actions" in html  # 按「核准…」直接跳到確認區，不用自己往下找
    reject = form_for(forms(html), "reject")
    assert "note" in reject["fields"] and "拒絕" in reject["attrs"]["data-label"]

    confirm = detail(work_order_id, confirm="approve").text
    assert page_actions(confirm) == {"approve"}  # 確認畫面只做核准這一件事
    approve = form_for(forms(confirm), "approve")
    assert "確認核准" in parse(confirm).buttons
    assert approve["attrs"].get("data-next") == f"?work_order_id={work_order_id}"  # 核准完回到一般畫面
    assert state_after(submit(as_user("supervisor_a"), approve, note="已核對資料與文件引用")) == "APPROVED"


@pytest.mark.parametrize("state", ["PENDING_SUPERVISOR_APPROVAL", "APPROVED", "ASSIGNED", "IN_PROGRESS",
                                   "PENDING_VERIFICATION", "CLOSED", "REJECTED"])
def test_supervisor_buttons_follow_the_state_machine(state):
    """主管頁上出現的按鈕，剛好是狀態機允許主管在這個狀態做的動作。"""
    _, work_order_id, _ = work_order_in(state)
    assert page_actions(detail(work_order_id).text) == expected_actions(state, "supervisor")


def test_forms_carry_idempotency_key_and_version_so_double_click_counts_once():
    """每次打開頁面，表單都有新的 Idempotency-Key 和目前版本；連點兩次（同一個 key）只指派一次。"""
    _, work_order_id, version = work_order_in("APPROVED")
    first_key = form_for(forms(detail(work_order_id).text), "assign")["attrs"]["data-key"]
    assign = form_for(forms(detail(work_order_id).text), "assign")
    assert assign["attrs"]["data-key"] != first_key
    assert int(assign["hidden"]["expected_version"]) == version
    assert assign["options"]["assignee_id"] == ["technician_a", "technician_b"]  # 只能指派給技師

    supervisor = as_user("supervisor_a")
    first = submit(supervisor, assign, assignee_id="technician_a")
    second = submit(supervisor, assign, assignee_id="technician_a")
    assert first.status_code == second.status_code == 200
    assert first.json()["data"] == second.json()["data"]
    assert audit_actions(work_order_id).count("assign") == 1


def test_old_page_cannot_overwrite_newer_changes():
    """主管 A 開著舊的確認畫面時，主管 B 先改了草稿：主管 A 再按核准回 409，要重新整理（不採最後寫入覆蓋）。"""
    _, work_order_id, _ = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    old_approve = form_for(forms(detail(work_order_id, confirm="approve").text), "approve")
    edit = form_for(forms(detail(work_order_id, account_id="supervisor_b").text), "edit_draft")
    assert submit(as_user("supervisor_b"), edit, priority="critical", edit_reason="現場有焦味").status_code == 200

    response = submit(as_user("supervisor_a"), old_approve)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERSION_CONFLICT"


def test_audit_timeline_can_be_filtered():
    """稽核時間線完整列出每一筆（包括被擋下的），可以篩選操作人、動作、模型／備援（docs/05 第 8 節）。"""
    work_order = demo.create_sample("normal")
    work_order_id = work_order["work_order_id"]
    approve = form_for(forms(detail(work_order_id, confirm="approve").text), "approve")
    assert state_after(submit(as_user("supervisor_a"), approve)) == "APPROVED"
    assert act(work_order_id, "assign", "technician_a", 2).status_code == 403  # 技師想指派：被擋下，留下安全紀錄

    def actions(**filters):
        return [action for action, _ in timeline_rows(detail(work_order_id, **filters).text)]

    assert actions() == ["decision_suggestion", "create_draft", "approve", "security_rejection"]
    assert {actor for _, actor in timeline_rows(detail(work_order_id, actor="supervisor_a").text)} == {"supervisor_a"}
    assert actions(action="security_rejection") == ["security_rejection"]
    # 建議和用它建立的草稿，都記下是哪個模型（這裡是規則版）產生的
    assert actions(model="rule-baseline-v1") == ["decision_suggestion", "create_draft"]
    assert actions(model="fallback") == []  # 規則版沒有用到備援
    assert "沒有符合條件的紀錄" in detail(work_order_id, model="fallback").text

    rejection = section(detail(work_order_id, action="security_rejection").text, "audit-timeline")
    assert "技師 A" in rejection and "被擋下" in rejection and "FORBIDDEN" in rejection


def draft_from_suggestion(**changes):
    """主管用決策建議（預設是 AI 版）照原樣建立草稿；changes：建立時改掉的欄位。回傳 work_order_id。"""
    case_id = new_case()
    request = {"evidence_ids": []}
    for record_type, field, version, data in [
        ("intake", "intake_id", "intake-v1", {"site_code": "TPE-01", "asset_id": "RTU-03", "asset_description": None,
                                              "symptom_summary": "出風口的風是熱的", "impact_level": "medium",
                                              "safety_concern": False}),
        ("fault_analysis", "fault_analysis_id", "rtu-fault-v1.0.0",
         {"label": "oa_damper_stuck", "confidence": 0.87, "low_confidence": False}),
        ("knowledge_answer", "knowledge_answer_id", "rtu-kb-v1.0.0",
         {"answer": "依核准文件檢查風門命令與回授。", "answer_status": "grounded", "refusal_reason": None}),
    ]:
        record_id = str(uuid4())
        upstream.register(record_type, record_id, case_id, data, version)
        request[field] = record_id
    supervisor = as_user("supervisor_a")
    suggestion = supervisor.post(f"/api/v1/cases/{case_id}/decision-suggestions", json=request)
    assert suggestion.status_code == 200, suggestion.text
    data = suggestion.json()["data"]
    draft = supervisor.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key(), json={
        "decision_suggestion_id": data["decision_suggestion_id"], "title": data["suggested_title"],
        "priority": data["suggested_priority"], "description": data["description"],
        "recommended_actions": data["suggested_actions"], "safety_notes": data["safety_notes"], **changes})
    assert draft.status_code == 201, draft.text
    return draft.json()["data"]["work_order_id"]


def test_supervisor_sees_where_the_draft_came_from(fake_model):
    """草稿是 AI 產生的、AI 不能用時改用的固定模板、還是主管自己填的：主管頁都看得到；備援可以篩出來。"""
    fake_model(agree)
    ai_draft = draft_from_suggestion()
    summary = section(detail(ai_draft).text, "work-order-summary")
    assert "AI 建議（gemma4:12b-it-q4_K_M）" in summary and "建立時改了" not in summary
    assert "AI 版沒有校準過的信心分數" in summary and "規則版" not in summary

    fake_model(llm.LLMUnavailable("模型服務沒有回應", code="LLM_UNAVAILABLE"))
    fallback_draft = draft_from_suggestion()
    html = detail(fallback_draft).text
    assert "固定模板" in section(html, "work-order-summary")
    assert "規則版沒有信心分數" in section(html, "work-order-summary")
    assert agent.WARNING_MESSAGES["llm_unavailable"] in section(html, "warnings")
    assert [action for action, _ in timeline_rows(detail(fallback_draft, model="fallback").text)] == [
        "decision_suggestion", "create_draft"]

    _, manual_draft, _ = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    summary = section(detail(manual_draft).text, "work-order-summary")
    assert "主管自己填寫" in summary and "主管自己填寫的草稿沒有信心分數" in summary


def test_supervisor_sees_model_warnings_and_what_was_changed(fake_model):
    """模型自己寫的警告：另外一區顯示（僅供參考），不混進系統的警告；建立時改掉建議的內容：草稿來源寫出改了什麼。"""
    fake_model(lambda agent_input: {**agree(agent_input), "warnings": ["模型自己的提醒"]})
    html = detail(draft_from_suggestion()).text
    assert "模型自己的提醒" in section(html, "model-warnings")
    assert 'id="warnings"' not in html or "模型自己的提醒" not in section(html, "warnings")

    changed = detail(draft_from_suggestion(title="主管改過的標題", recommended_actions=["主管改過的處置"])).text
    assert "建立時改了：標題、建議處置" in section(changed, "work-order-summary")


def test_timeline_shows_blocked_reads_from_the_case_page():
    """有人在共用案件頁看不該看的案件被擋下：同一條稽核紀錄，主管頁的時間線也看得到。"""
    from app.main import app  # 共用案件頁掛在主程式上

    case_id, work_order_id, _ = work_order_in("ASSIGNED")
    reporter = TestClient(app)
    reporter.post("/api/v1/demo/session", json={"account_id": "reporter_a"})
    assert reporter.get(f"/api/v1/cases/{case_id}").status_code == 404

    timeline = section(detail(work_order_id).text, "audit-timeline")
    assert "被擋下：想「查看案件」" in timeline and "報修者 A" in timeline


def test_unknown_work_order_on_the_supervisor_page():
    """找不到的工單（或 ID 格式不對）：回 404，說找不到。"""
    for work_order_id in (str(uuid4()), "not-a-uuid"):
        response = detail(work_order_id)
        assert response.status_code == 404
        assert "找不到這張工單" in response.text


def test_text_on_the_page_is_escaped():
    """工單內容裡的 HTML 只當文字顯示，不會被瀏覽器執行。"""
    _, work_order_id, _ = work_order_in("ASSIGNED", title="<script>alert(1)</script>")
    for html in (detail(work_order_id).text, as_user("technician_a").get(TECHNICIAN_PAGE).text):
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


# ---------- 技師頁 ----------

def test_technician_only_sees_own_work_orders():
    """技師頁只列出指派給登入技師的工單（docs/05 第 8 節）。"""
    work_order_in("ASSIGNED", title="技師 A 的工單", technician="technician_a")
    work_order_in("IN_PROGRESS", title="技師 B 的工單", technician="technician_b")
    work_order_in("PENDING_SUPERVISOR_APPROVAL", title="還沒指派的工單")

    html = as_user("technician_a").get(TECHNICIAN_PAGE).text
    assert "技師 A 的工單" in html
    assert "技師 B 的工單" not in html and "還沒指派的工單" not in html
    html = as_user("technician_b").get(TECHNICIAN_PAGE).text
    assert "技師 B 的工單" in html and "技師 A 的工單" not in html


@pytest.mark.parametrize("state", ["ASSIGNED", "IN_PROGRESS", "PENDING_VERIFICATION", "CLOSED"])
def test_technician_page_never_has_a_close_button(state):
    """技師頁的按鈕照狀態機（只有開始作業、送交驗證）；不管工單在哪個狀態，都找不到結案按鈕。"""
    _, work_order_id, _ = work_order_in(state)
    html = as_user("technician_a").get(TECHNICIAN_PAGE).text
    assert work_order_id in html
    assert page_actions(html) == expected_actions(state, "technician")
    assert "verify_and_close" not in html
    assert not [text for text in parse(html).buttons if "結案" in text]


def test_technician_closing_through_the_api_is_still_blocked():
    """技師就算直接呼叫 API 結案，也會被伺服器擋下（403）；主管頁的時間線看得到這次嘗試。"""
    _, work_order_id, version = work_order_in("PENDING_VERIFICATION")
    response = act(work_order_id, "verify_and_close", "technician_a", version,
                   note="我自己結案", verification_checklist=[{"item": "風門開關正常", "passed": True}])
    assert response.status_code == 403

    timeline = section(detail(work_order_id).text, "audit-timeline")
    assert "技師 A" in timeline and "被擋下" in timeline and "FORBIDDEN" in timeline


def test_technician_sees_why_the_work_was_returned():
    """主管退回重做時寫的原因，技師頁看得到，而且可以再送一次驗證。"""
    _, work_order_id, version = work_order_in("PENDING_VERIFICATION")
    assert state_after(act(work_order_id, "return_to_work", "supervisor_a", version,
                           note="風門還是卡住，請再檢查")) == "IN_PROGRESS"
    html = as_user("technician_a").get(TECHNICIAN_PAGE).text
    assert "風門還是卡住，請再檢查" in html
    assert page_actions(html) == {"submit_for_verification"}


# ---------- 整條流程 ----------

def test_whole_flow_from_the_pages():
    """從頁面走完整條流程：主管確認後核准 → 指派 → 技師開始作業、填清單與附件、送驗 → 主管看回報、驗證結案。"""
    work_order = demo.create_sample("normal")
    work_order_id = work_order["work_order_id"]
    supervisor, technician = as_user("supervisor_a"), as_user("technician_a")

    approve = form_for(forms(detail(work_order_id, confirm="approve").text), "approve")
    assert state_after(submit(supervisor, approve, note="已核對資料與文件引用")) == "APPROVED"
    assign = form_for(forms(detail(work_order_id).text), "assign")
    assert state_after(submit(supervisor, assign, assignee_id="technician_a")) == "ASSIGNED"

    start = form_for(forms(technician.get(TECHNICIAN_PAGE).text), "start_work")
    assert state_after(submit(technician, start)) == "IN_PROGRESS"
    report = form_for(forms(technician.get(TECHNICIAN_PAGE).text), "submit_for_verification")
    items = work_order["recommended_actions"] + work_order["safety_notes"]
    assert report["checklists"] == {"completion.checklist_results": items}
    assert {"completion.work_summary", "completion.attachments", "completion.technician_note"} <= set(report["fields"])
    completion = {
        "work_summary": "調整外氣風門連桿",
        "checklist_results": [{"item": item, "passed": True} for item in items],
        "attachments": ["現場照片-1.jpg"],
        "technician_note": "已測試全開、全關",
    }
    assert state_after(submit(technician, report, completion=completion)) == "PENDING_VERIFICATION"

    html = detail(work_order_id).text
    assert "現場照片-1.jpg" in section(html, "completion-report")  # 主管看得到技師的回報
    close = form_for(forms(html), "verify_and_close")
    assert "note" in close["fields"] and close["checklists"]["verification_checklist"]
    checklist = [{"item": item, "passed": True} for item in close["checklists"]["verification_checklist"]]
    assert state_after(submit(supervisor, close, note="現場確認正常", verification_checklist=checklist)) == "CLOSED"


def test_demo_data_creates_drafts_waiting_for_approval():
    """展示資料：新增 2 張等待主管核准的草稿，跟正式流程一樣由系統產生；第 2 張上游有問題，帶著警告。"""
    samples = demo.create_samples()
    assert len(samples) == 2
    for work_order in samples:
        assert work_order["case_state"] == "PENDING_SUPERVISOR_APPROVAL"
        assert work_order["created_by"] == "system_agent"
        assert work_order["evidence_refs"]
    assert [bool(work_order["warnings"]) for work_order in samples] == [False, True]


def test_demo_drafts_cite_records_saved_in_the_shared_tables():
    """
    展示資料引用的 M1、M3、M4 紀錄真的存在共用資料表、屬於同一個案件（不是只登記在記憶體）：
    伺服器重開也查得到，主管才核准得了（核准前會檢查引用的紀錄）。
    """
    for work_order in demo.create_samples():
        upstream.reset()  # 只看共用資料表，不靠記憶體裡登記的紀錄
        cited = {ref["record_type"]: ref for ref in work_order["evidence_refs"]}
        assert set(cited) == {"intake", "fault_analysis", "knowledge_answer"}
        for record_type, ref in cited.items():
            record = upstream.get(record_type, ref["id"], work_order["case_id"])
            assert record["version"] == ref["version"]
        response = act(work_order["work_order_id"], "approve", "supervisor_a", work_order["version"])
        assert response.status_code == 200, response.text


def test_demo_ai_drafts_match_drafts_made_through_the_api(fake_model):
    """AI 版的展示資料跟透過 API 建立的一樣：模型自己寫的提醒帶進草稿、草稿來源寫明沒有改過建議。"""
    fake_model(lambda agent_input: {**agree(agent_input), "warnings": ["模型自己的提醒"]})
    work_order = demo.create_sample("needs_review", method="llm")
    assert work_order["origin"] == {"method": "llm", "model_version": llm.MODEL_VERSION, "fallback_used": False,
                                    "changed_fields": []}
    assert work_order["model_warnings"] == ["模型自己的提醒"]
    assert "模型自己的提醒" in section(detail(work_order["work_order_id"]).text, "model-warnings")


# ---------- 第 8 步：從 M3 頁面一鍵交接過來（docs/03 第 7 節：一鍵把 fault_analysis_id 交給 M5） ----------

def handoff(case_id, fault_analysis_id, account_id="supervisor_a"):
    """M3 頁面的「前往 M5 主管工單」：帶著案件和故障分析的編號打開主管頁。"""
    return as_user(account_id).get(SUPERVISOR_PAGE, params={"case_id": case_id, "fault_analysis_id": fault_analysis_id})


def handoff_forms(html, path):
    """交接區裡呼叫某個 API 的表單。"""
    return [form for form in forms(section(html, "m3-handoff")) if form["attrs"]["data-url"].endswith(path)]


def test_m3_handoff_shows_the_analysis_and_what_is_still_missing():
    """交接過來看得到這筆分析（類別、信心、低信心警告）；M1 報修、M4 回答還沒有時，寫明缺什麼、去哪裡補，也還不能產生建議。"""
    case_id = new_case()
    analysis_id = m3_analysis(case_id, confidence=0.45, low_confidence=True)
    page = handoff(case_id, analysis_id)
    assert page.status_code == 200
    panel = section(page.text, "m3-handoff")
    assert analysis_id in panel and case_id in panel and "外氣風門卡住" in panel and "0.45" in panel
    assert "不能當成已確認的故障" in panel
    assert "還沒有 M1 報修紀錄" in panel and 'href="/demo/intake"' in panel
    assert "還沒有 M4 查手冊的回答" in panel and f'href="/demo/knowledge?case_id={case_id}"' in panel
    assert not handoff_forms(page.text, "/decision-suggestions")


def test_m3_handoff_of_an_analysis_that_could_not_decide_says_so_in_chinese():
    """M3 判斷不出來（拒答時存 label="unknown"、低信心）：交接區寫「無法判定」並帶低信心警告，不是只顯示英文 unknown。"""
    case_id = new_case()
    analysis_id = m3_analysis(case_id, label="unknown", confidence=0.31, low_confidence=True)
    panel = section(handoff(case_id, analysis_id).text, "m3-handoff")
    assert "無法判定，信心 0.31" in panel or "無法判定（unknown），信心 0.31" in panel
    assert "不能當成已確認的故障" in panel


def test_m3_handoff_with_an_analysis_of_another_case_shows_nothing_about_it():
    """分析不屬於網址上的案件：跟找不到一樣（404），不顯示那筆分析的內容，也不透露它在哪個案件。"""
    case_id, other_case = new_case(), new_case()
    page = handoff(case_id, m3_analysis(other_case))
    assert page.status_code == 404
    panel = section(page.text, "m3-handoff")
    assert "找不到這筆故障分析" in panel and "外氣風門卡住" not in panel
    assert other_case not in page.text


def test_m3_handoff_becomes_a_draft_waiting_for_approval():
    """M1、M4 都有資料：主管在交接區產生建議（選用哪一筆 M4 回答），再照建議建立草稿；草稿引用這筆分析、等主管核准。"""
    case_id = new_case()
    analysis_id, intake_id, answer_id = m3_analysis(case_id), m1_intake(case_id), m4_answer(case_id)
    supervisor = as_user("supervisor_a")
    [suggest] = handoff_forms(handoff(case_id, analysis_id).text, f"/api/v1/cases/{case_id}/decision-suggestions")
    assert (suggest["hidden"]["intake_id"], suggest["hidden"]["fault_analysis_id"]) == (intake_id, analysis_id)
    assert suggest["options"]["knowledge_answer_id"] == [answer_id]
    assert submit(supervisor, suggest, knowledge_answer_id=answer_id).status_code == 200

    page = handoff(case_id, analysis_id)
    assert "固定模板" in section(page.text, "m3-handoff")  # 測試不連真的模型：用了備援要標出來
    [draft] = handoff_forms(page.text, f"/api/v1/cases/{case_id}/work-order-drafts")
    assert {"title", "priority", "description", "recommended_actions", "safety_notes"} <= set(draft["fields"])
    created = submit(supervisor, draft, title="檢查 RTU 外氣風門作動", priority="high")
    assert created.status_code == 201, created.text
    work_order = created.json()["data"]
    assert work_order["case_state"] == "PENDING_SUPERVISOR_APPROVAL"
    assert ("fault_analysis", analysis_id) in {(ref["record_type"], ref["id"]) for ref in created.json()["evidence"]}

    page = handoff(case_id, analysis_id)
    assert f'href="?work_order_id={work_order["work_order_id"]}"' in section(page.text, "m3-handoff")
    assert not handoff_forms(page.text, "/work-order-drafts")  # 一個案件只有一張工單：不再給建立草稿的表單
    assert work_order["work_order_id"] in queue(page.text, "pending_approval")

