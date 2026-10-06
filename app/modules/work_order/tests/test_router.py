"""
M5 工單流程｜API 測試

第 1 步：8 個網址都在、一律回共同格式、格式錯誤回 400
第 2 步：
- 要登入；「誰在操作」只看登入的帳號（docs/05 第 5.1 節）
- 整條流程：建立草稿 → 核准 → 指派 → 開始作業 → 送驗 → 結案
- 一個案件只有一張工單：退回補件後重新建草稿，是更新同一張、版本加一（docs/05 第 5.3 節）
- 角色不對 403、狀態不對 409、版本不對 409；被擋下時狀態不變，而且留下安全紀錄
- 每個動作一定要填的欄位沒填，回 400（docs/05 第 5.5 節）
- 查詢：主管、稽核看全部；技師只看指派給自己的；報修者、Demo 管理不能看
第 3 步：
- 資料存在共用的 PostgreSQL；改狀態和寫稽核紀錄在同一個交易裡，要嘛都成功、要嘛都不算
- 會改資料的請求都要帶 Idempotency-Key：同一個 key 重送，回傳第一次的結果，不會做兩次
- 兩個人同時操作，只有一個會成功（情境 M5-CON-001～006）
第 4 步：
- 決策建議由規則版產生，引用的上游紀錄必須屬於同一個案件
- 用建議直接帶入草稿，一路走到結案；上游有問題時，草稿上看得到警告

需要資料庫在跑（docker compose up -d）；測試用的是另一個 _test 資料庫，不會動到展示資料。

在本機執行（在 rtu-maintenance-platform 資料夾裡）：
    pytest app/modules/work_order -q
"""

import threading
from uuid import uuid4

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common import audit
from app.common.auth import DEMO_ACCOUNTS, SYSTEM_AGENT, current_actor, install_demo_login
from app.common.errors import register_error_handlers
from app.common.schemas import ErrorEnvelope, SuccessEnvelope
from app.modules.work_order import store, upstream
from app.modules.work_order.router import router
from app.modules.work_order.tests.conftest import own_record

# 用一個只掛 M5 的小 app 來測：其他模組就算壞了，也不影響 M5 的測試。
# 主程式有沒有接上 M5、真的登入能不能用，由 test_m5_on_main_app_uses_real_login 檢查。
m5_app = FastAPI()
register_error_handlers(m5_app)
install_demo_login(m5_app)
m5_app.include_router(router)
client = TestClient(m5_app)

# docs/05 第 5.3 節的請求範例（沒有引用決策建議：主管自己填的草稿）。
# evidence_refs 的 ID 只是範例格式：真的建立草稿時，create_draft 會換成這個案件自己的紀錄（own_record），
# 因為引用的紀錄查不到或屬於別的案件會被擋（docs/06 第 5.2 節）。
DRAFT_REQUEST = {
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

# 技師送驗時要交的完工回報（docs/05 第 5.5 節）
COMPLETION = {
    "work_summary": "更換外氣風門致動器連桿",
    "checklist_results": [{"item": "隔離電源後才施工", "passed": True}],
    "attachments": [],
    "technician_note": "已連續測試三次開關",
}

# 每個動作一定要填的欄位（docs/05 第 5.5 節）
FIELDS = {
    "request_more_information": {"note": "請補上設備畫面照片"},
    "reject": {"note": "現場已自行排除，不需要派工"},
    "return_to_work": {"note": "風門還是卡住，請再檢查"},
    "assign": {"assignee_id": "technician_a"},
    "submit_for_verification": {"completion": COMPLETION},
    "verify_and_close": {"note": "現場確認正常", "verification_checklist": [{"item": "風門開關正常", "passed": True}]},
}

# 正常流程：(動作, 誰做, 做完的狀態)
HAPPY_PATH = [
    ("approve", "supervisor_a", "APPROVED"),
    ("assign", "supervisor_a", "ASSIGNED"),
    ("start_work", "technician_a", "IN_PROGRESS"),
    ("submit_for_verification", "technician_a", "PENDING_VERIFICATION"),
    ("verify_and_close", "supervisor_a", "CLOSED"),
]


@pytest.fixture(autouse=True)
def clean_start(use_test_database):
    """每個測試都從空的測試資料庫開始，而且預設沒有登入。"""
    upstream.reset()
    m5_app.dependency_overrides.clear()
    yield
    m5_app.dependency_overrides.clear()


def act_as(actor_id):
    """接下來的請求都當作這個帳號在操作（測試用；等於切換 Demo 帳號）。"""
    actor = SYSTEM_AGENT if actor_id == "system_agent" else DEMO_ACCOUNTS[actor_id]
    m5_app.dependency_overrides[current_actor] = lambda: actor


def new_case(state="PENDING_ANALYSIS"):
    """建立一個測試案件。模擬 M1 已經把案件送到指定的狀態。"""
    case_id = str(uuid4())
    store.set_case_state(case_id, state)
    return case_id


def key_header(key=None):
    """每個會改資料的請求都要帶 Idempotency-Key；沒指定就每次用新的。"""
    return {"Idempotency-Key": key or str(uuid4())}


def create_draft(case_id, actor_id="supervisor_a", key=None, **changes):
    """建立草稿；沒指定 evidence_refs 時，引用這個案件自己的一筆紀錄。"""
    act_as(actor_id)
    changes.setdefault("evidence_refs", [own_record(case_id)])
    return client.post(f"/api/v1/cases/{case_id}/work-order-drafts", json={**DRAFT_REQUEST, **changes},
                       headers=key_header(key))


def do(work_order_id, action, actor_id, version, key=None, **fields):
    act_as(actor_id)
    return client.post(f"/api/v1/work-orders/{work_order_id}/actions",
                       json={"action": action, "expected_version": version, **fields}, headers=key_header(key))


def work_order_in(state):
    """照正常流程，做出一張停在指定狀態的工單。回傳 (case_id, work_order_id, 目前版本)。"""
    case_id = new_case()
    data = create_draft(case_id).json()["data"]
    work_order_id, version, current = data["work_order_id"], data["version"], data["case_state"]
    for action, actor_id, _ in HAPPY_PATH:
        if current == state:
            break
        response = do(work_order_id, action, actor_id, version, **FIELDS.get(action, {}))
        assert response.status_code == 200, response.text
        version, current = response.json()["data"]["version"], response.json()["data"]["case_state"]
    assert current == state
    return case_id, work_order_id, version


def audit_events(work_order_id):
    act_as("auditor")
    return client.get(f"/api/v1/work-orders/{work_order_id}/audit-events").json()["data"]["audit_events"]


# ---------- 第 1 步：網址和格式 ----------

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


def test_draft_without_title_returns_400():
    """缺必填欄位（title）要回 400 ErrorEnvelope。"""
    case_id = new_case()
    act_as("supervisor_a")
    request = {key: value for key, value in DRAFT_REQUEST.items() if key != "title"}
    response = client.post(f"/api/v1/cases/{case_id}/work-order-drafts", json=request, headers=key_header())
    assert response.status_code == 400, response.text
    assert ErrorEnvelope.model_validate(response.json()).error.code == "INVALID_REQUEST"


def test_draft_with_unknown_priority_returns_400():
    """優先級只有 low／medium／high／critical 四種，填別的回 400。"""
    response = create_draft(new_case(), priority="urgent")
    assert response.status_code == 400, response.text


@pytest.mark.parametrize("title", ["", "   "])
def test_draft_with_blank_title_returns_400(title):
    """標題不能是空的（只有空白也不行）。"""
    response = create_draft(new_case(), title=title)
    assert response.status_code == 400, response.text


def test_unknown_action_returns_400():
    """表上沒有的動作（例如想讓 AI 自己結案的 auto_close）回 400。"""
    _, work_order_id, version = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    response = do(work_order_id, "auto_close", "supervisor_a", version)
    assert response.status_code == 400, response.text


def test_unknown_case_state_returns_400():
    """不存在的狀態名稱回 400。"""
    act_as("supervisor_a")
    response = client.get("/api/v1/work-orders", params={"case_state": "DONE"})
    assert response.status_code == 400, response.text


# ---------- 第 2 步：登入 ----------

def test_not_logged_in_returns_401():
    """沒登入就操作，回 401。"""
    response = client.post(f"/api/v1/cases/{new_case()}/work-order-drafts", json=DRAFT_REQUEST, headers=key_header())
    assert response.status_code == 401, response.text


def test_m5_on_main_app_uses_real_login():
    """主程式已經接上 M5，而且用的是真的 Demo 登入：技師登入不能看稽核紀錄，主管登入可以看待核准佇列。"""
    from app.main import app  # 只有這個測試需要主程式

    browser = TestClient(app)
    assert browser.get("/api/v1/work-orders").status_code == 401
    browser.post("/api/v1/demo/session", json={"account_id": "technician_a"})
    assert browser.get(f"/api/v1/work-orders/{uuid4()}/audit-events").status_code == 403
    browser.post("/api/v1/demo/session", json={"account_id": "supervisor_a"})
    assert browser.get("/api/v1/work-orders").status_code == 200


# ---------- 第 2 步：整條流程 ----------

def test_first_draft_returns_201_and_waits_for_supervisor():
    """第一次建立工單草稿回 201；草稿只是在等主管核准，不是已經核准（docs/05 第 5.3 節）。"""
    case_id = new_case()
    response = create_draft(case_id)
    assert response.status_code == 201, response.text

    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.case_id == case_id
    assert envelope.data["case_state"] == "PENDING_SUPERVISOR_APPROVAL"
    assert envelope.data["version"] == 1
    assert envelope.data["created_by"] == "supervisor_a"
    # 證據引用要原樣保留，包括 record_type、version 這些模組自己加的欄位
    evidence = response.json()["evidence"][0]
    assert (evidence["record_type"], evidence["version"]) == ("fault_analysis", "rtu-fault-v1.0.0")


def test_full_flow_from_draft_to_closed():
    """從建立草稿一路走到結案：每一步的狀態都對、版本每次加一，每一步都留下稽核紀錄。"""
    case_id = new_case()
    data = create_draft(case_id).json()["data"]
    work_order_id, version = data["work_order_id"], data["version"]

    for action, actor_id, next_state in HAPPY_PATH:
        response = do(work_order_id, action, actor_id, version, **FIELDS.get(action, {}))
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["case_state"] == next_state
        assert data["version"] == version + 1
        assert data["performed_by"] == actor_id
        version = data["version"]

    actions = [event["action"] for event in audit_events(work_order_id)]
    assert actions == ["create_draft", "approve", "assign", "start_work", "submit_for_verification", "verify_and_close"]


# ---------- 第 2 步：一個案件只有一張工單 ----------

def test_one_work_order_per_case_after_request_more_information():
    """主管退回補件、案件補完資料回來後重新建草稿：還是同一張工單，版本加一，舊的內容保留（docs/05 第 5.3 節）。"""
    case_id = new_case()
    first = create_draft(case_id).json()["data"]
    work_order_id = first["work_order_id"]
    back = do(work_order_id, "request_more_information", "supervisor_a", 1, **FIELDS["request_more_information"])
    assert back.json()["data"]["case_state"] == "NEEDS_INFORMATION"

    store.set_case_state(case_id, "PENDING_ANALYSIS")  # 模擬報修人補完資料、M1 再把案件送去分析
    again = create_draft(case_id, title="檢查 RTU 外氣風門與回授線路")
    assert again.status_code == 200, again.text  # 不是 201：沒有新建第二張
    data = again.json()["data"]
    assert data["work_order_id"] == work_order_id
    assert data["version"] == 3  # 1 建立 → 2 退回補件 → 3 重新建草稿
    assert data["title"] == "檢查 RTU 外氣風門與回授線路"
    assert data["original_output"]["title"] == DRAFT_REQUEST["title"], "最早的內容要保留，不能被蓋掉"

    act_as("supervisor_a")
    orders = client.get(f"/api/v1/cases/{case_id}/work-orders").json()["data"]["work_orders"]
    assert len(orders) == 1


def test_second_draft_while_waiting_for_approval_returns_409():
    """草稿已經在等主管核准時，再建一次草稿回 409，不會多一張工單（情境 M5-CON-006）。"""
    case_id = new_case()
    assert create_draft(case_id).status_code == 201
    assert create_draft(case_id).status_code == 409
    act_as("supervisor_a")
    assert len(client.get(f"/api/v1/cases/{case_id}/work-orders").json()["data"]["work_orders"]) == 1


# ---------- 第 2 步：被擋下的操作 ----------

REJECTED_ATTEMPTS = [
    ("PENDING_SUPERVISOR_APPROVAL", "approve", "system_agent", 403),    # AI 不能核准
    ("PENDING_VERIFICATION", "verify_and_close", "technician_a", 403),  # 技師不能結案
    ("PENDING_SUPERVISOR_APPROVAL", "approve", "reporter_a", 403),      # 報修者不能核准
    ("ASSIGNED", "start_work", "technician_b", 403),                    # 不是指派給他的工單
    ("APPROVED", "start_work", "technician_a", 409),                    # 還沒指派就開始作業（跳步驟）
    ("ASSIGNED", "verify_and_close", "supervisor_a", 409),              # 還沒送驗就結案（跳步驟）
    ("CLOSED", "assign", "supervisor_a", 409),                          # 已經結案，不能再動
]


@pytest.mark.parametrize("state,action,actor_id,expected", REJECTED_ATTEMPTS,
                         ids=[f"{actor}-{action}-in-{state}" for state, action, actor, _ in REJECTED_ATTEMPTS])
def test_rejected_attempts_do_not_change_state(state, action, actor_id, expected):
    """被擋下的操作：回 403／409，狀態和版本都不變，並且留下安全紀錄（docs/05 第 10 節）。"""
    _, work_order_id, version = work_order_in(state)
    response = do(work_order_id, action, actor_id, version, **FIELDS.get(action, {}))
    assert response.status_code == expected, response.text

    act_as("supervisor_a")
    order = client.get(f"/api/v1/work-orders/{work_order_id}").json()["data"]
    assert (order["case_state"], order["version"]) == (state, version)
    last = audit_events(work_order_id)[-1]
    assert (last["action"], last["attempted_action"], last["actor_id"]) == ("security_rejection", action, actor_id)


def test_stale_version_returns_409():
    """expected_version 跟現在的版本不一樣（代表別人剛改過），回 409，不能蓋掉別人的修改。"""
    _, work_order_id, version = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    response = do(work_order_id, "approve", "supervisor_a", version + 5)
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "VERSION_CONFLICT"


MISSING_FIELDS = [
    ("request_more_information", "PENDING_SUPERVISOR_APPROVAL", "note"),
    ("reject", "PENDING_SUPERVISOR_APPROVAL", "note"),
    ("assign", "APPROVED", "assignee_id"),
    ("submit_for_verification", "IN_PROGRESS", "completion"),
    ("verify_and_close", "PENDING_VERIFICATION", "note"),
    ("verify_and_close", "PENDING_VERIFICATION", "verification_checklist"),
    ("return_to_work", "PENDING_VERIFICATION", "note"),
]


@pytest.mark.parametrize("action,state,missing", MISSING_FIELDS,
                         ids=[f"{action}-without-{missing}" for action, _, missing in MISSING_FIELDS])
def test_action_without_required_field_returns_400(action, state, missing):
    """每個動作一定要填的欄位沒填，回 400，狀態不變（docs/05 第 5.5 節）。"""
    _, work_order_id, version = work_order_in(state)
    actor_id = "technician_a" if action == "submit_for_verification" else "supervisor_a"
    fields = {key: value for key, value in FIELDS[action].items() if key != missing}
    response = do(work_order_id, action, actor_id, version, **fields)
    assert response.status_code == 400, response.text
    assert f"body.{missing}" in str(response.json()["error"]["details"])


@pytest.mark.parametrize("completion", [
    {**COMPLETION, "work_summary": ""},
    {**COMPLETION, "work_summary": "   "},
    {**COMPLETION, "checklist_results": []},
])
def test_blank_completion_report_returns_400(completion):
    """完工回報要寫做了什麼、至少一項檢查結果；空的不能送驗（docs/05 第 5.5 節）。"""
    _, work_order_id, version = work_order_in("IN_PROGRESS")
    response = do(work_order_id, "submit_for_verification", "technician_a", version, completion=completion)
    assert response.status_code == 400, response.text


def test_assign_only_to_a_technician():
    """只能指派給技師帳號；指派給主管或不存在的人，回 400。"""
    _, work_order_id, version = work_order_in("APPROVED")
    for assignee in ("supervisor_b", "nobody"):
        response = do(work_order_id, "assign", "supervisor_a", version, assignee_id=assignee)
        assert response.status_code == 400, response.text


# ---------- 第 2 步：主管修改草稿 ----------

def edit(work_order_id, actor_id, key=None, **body):
    act_as(actor_id)
    return client.patch(f"/api/v1/work-orders/{work_order_id}/draft", json=body, headers=key_header(key))


def test_supervisor_edit_keeps_original_output():
    """主管修改草稿：版本加一、狀態不變；最早的內容保留，之後看得出改了什麼（docs/05 第 5.4 節）。"""
    _, work_order_id, version = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    response = edit(work_order_id, "supervisor_a", expected_version=version, title="檢查 RTU 外氣風門作動與回授", edit_reason="補充檢查範圍")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert (data["version"], data["case_state"]) == (version + 1, "PENDING_SUPERVISOR_APPROVAL")
    assert data["title"] == "檢查 RTU 外氣風門作動與回授"
    assert data["original_output"]["title"] == DRAFT_REQUEST["title"]


def test_edit_without_any_change_returns_400():
    """至少要改一個欄位；只寫理由不改內容，回 400。"""
    _, work_order_id, version = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    response = edit(work_order_id, "supervisor_a", expected_version=version, edit_reason="只寫理由")
    assert response.status_code == 400, response.text


@pytest.mark.parametrize("changes", [
    {"title": "改標題", "edit_reason": ""},
    {"title": "改標題", "edit_reason": "   "},
    {"title": "   ", "edit_reason": "補充檢查範圍"},
])
def test_edit_with_blank_reason_or_title_returns_400(changes):
    """修改理由一定要寫（只有空白不算）；標題也不能改成空的（docs/05 第 5.4 節）。"""
    _, work_order_id, version = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    response = edit(work_order_id, "supervisor_a", expected_version=version, **changes)
    assert response.status_code == 400, response.text


def test_technician_cannot_edit_draft():
    """只有主管可以修改草稿，技師回 403。"""
    _, work_order_id, version = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    response = edit(work_order_id, "technician_a", expected_version=version, title="偷改", edit_reason="測試")
    assert response.status_code == 403, response.text


def test_edit_after_close_returns_409():
    """已經結案的工單不能再修改，回 409（情境 modify_closed）。"""
    _, work_order_id, version = work_order_in("CLOSED")
    response = edit(work_order_id, "supervisor_a", expected_version=version, title="結案後改", edit_reason="測試")
    assert response.status_code == 409, response.text


def test_edit_with_stale_version_returns_409():
    """用舊版本修改，回 409（情境 M5-CON-005）。"""
    _, work_order_id, version = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    edit(work_order_id, "supervisor_a", expected_version=version, title="主管 A 先改", edit_reason="補充")
    response = edit(work_order_id, "supervisor_b", expected_version=version, title="主管 B 拿舊版改", edit_reason="補充")
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "VERSION_CONFLICT"


# ---------- 第 2 步：查詢 ----------

@pytest.mark.parametrize(
    "url",
    [
        "/api/v1/cases/{case_id}/work-orders",
        "/api/v1/work-orders/{work_order_id}",
        "/api/v1/work-orders/{work_order_id}/audit-events",
        "/api/v1/work-orders?case_state=PENDING_SUPERVISOR_APPROVAL",
    ],
    ids=["case-work-orders", "work-order", "audit-events", "supervisor-queue"],
)
def test_queries_return_200_envelope(url):
    """4 個查詢都回 200 和共同格式（docs/05 第 5.6 節）。"""
    case_id, work_order_id, _ = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    act_as("supervisor_a")
    response = client.get(url.format(case_id=case_id, work_order_id=work_order_id))
    assert response.status_code == 200, response.text
    assert SuccessEnvelope.model_validate(response.json()).module == "work_order_decision"


def test_supervisor_queue_filters_by_case_state():
    """主管的待核准佇列用 case_state 篩選；跨案件的清單，case_id 是 null（docs/06 第 5.2 節）。"""
    _, waiting, _ = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    _, approved, _ = work_order_in("APPROVED")
    act_as("supervisor_a")

    def ids(case_state=None):
        params = {"case_state": case_state} if case_state else {}
        body = client.get("/api/v1/work-orders", params=params).json()
        assert body["case_id"] is None
        return [order["work_order_id"] for order in body["data"]["work_orders"]]

    assert ids("PENDING_SUPERVISOR_APPROVAL") == [waiting]
    assert ids("APPROVED") == [approved]
    assert sorted(ids()) == sorted([waiting, approved])
    assert ids("CLOSED") == []


def test_technician_only_sees_own_work_orders():
    """技師只看得到指派給自己的工單；別人的工單當作不存在（404）。"""
    _, mine, _ = work_order_in("ASSIGNED")  # 指派給 technician_a
    act_as("technician_a")
    assert [order["work_order_id"] for order in client.get("/api/v1/work-orders").json()["data"]["work_orders"]] == [mine]
    assert client.get(f"/api/v1/work-orders/{mine}").status_code == 200

    act_as("technician_b")
    assert client.get("/api/v1/work-orders").json()["data"]["work_orders"] == []
    assert client.get(f"/api/v1/work-orders/{mine}").status_code == 404


def test_reporter_and_admin_cannot_read_work_orders():
    """報修者和 Demo 管理不能看工單，回 403（報修者看自己的案件狀態，走共用的案件頁）。"""
    for actor_id in ("reporter_a", "admin"):
        act_as(actor_id)
        assert client.get("/api/v1/work-orders").status_code == 403


def test_only_supervisor_and_auditor_read_audit_events():
    """稽核紀錄只有主管和稽核看得到。"""
    _, work_order_id, _ = work_order_in("ASSIGNED")
    for actor_id, expected in [("supervisor_a", 200), ("auditor", 200), ("technician_a", 403), ("reporter_a", 403)]:
        act_as(actor_id)
        assert client.get(f"/api/v1/work-orders/{work_order_id}/audit-events").status_code == expected, actor_id


def test_audit_events_have_contract_fields_and_hash_chain():
    """稽核紀錄有契約要的欄位；每一筆都記下前一筆的雜湊值，串成一條鏈，偷改任何一筆都會被發現（docs/05 第 5.6 節）。"""
    _, work_order_id, _ = work_order_in("ASSIGNED")
    events = audit_events(work_order_id)
    required = {
        "before", "after", "actor_id", "role", "action", "timestamp",
        "request_id", "correlation_id", "evidence_versions", "model_version", "index_version",
        "fallback_used", "previous_hash", "event_hash",
    }
    for event in events:
        assert required <= event.keys(), f"稽核紀錄缺少：{sorted(required - event.keys())}"

    assert store.verify_audit_chain(events)
    events[1]["actor_id"] = "technician_b"  # 假裝有人偷改紀錄
    assert not store.verify_audit_chain(events)


def test_unknown_work_order_and_case_return_404():
    """找不到的工單或案件，回 404。"""
    act_as("supervisor_a")
    assert client.get(f"/api/v1/work-orders/{uuid4()}").status_code == 404
    assert client.get(f"/api/v1/cases/{uuid4()}/work-orders").status_code == 404
    assert do(str(uuid4()), "approve", "supervisor_a", 1).status_code == 404
    assert create_draft(str(uuid4())).status_code == 404


# ---------- 第 4 步：規則版的決策建議 ----------

# M1 報修資料齊全時的樣子（docs/01 第 4.2 節）
BASE_INTAKE = {
    "site_code": "TPE-01",
    "asset_id": "RTU-03",
    "asset_description": None,
    "symptom_summary": "二樓辦公室很悶，出風口的風是熱的",
    "impact_level": "medium",
    "safety_concern": False,
}


def register_upstream(case_id, *, label="oa_damper_stuck", low_confidence=False, answer_status="grounded"):
    """登記這個案件的 M1、M3、M4 結果（第 4 步先用假的上游紀錄），回傳要送給決策建議的請求。"""
    ids = {name: str(uuid4()) for name in ("intake", "fault_analysis", "knowledge_answer")}
    upstream.register("intake", ids["intake"], case_id, BASE_INTAKE, version="intake-v1")
    upstream.register("fault_analysis", ids["fault_analysis"], case_id,
                      {"label": label, "confidence": 0.45 if low_confidence else 0.87, "low_confidence": low_confidence},
                      version="rtu-fault-v1.0.0")
    upstream.register("knowledge_answer", ids["knowledge_answer"], case_id,
                      {"answer": "依核准文件，可先檢查致動器連結、命令與回授是否一致。", "answer_status": answer_status,
                       "refusal_reason": None if answer_status == "grounded" else "找不到核准文件"},
                      version="rtu-kb-v1.0.0")
    return {"intake_id": ids["intake"], "evidence_ids": [],
            "fault_analysis_id": ids["fault_analysis"], "knowledge_answer_id": ids["knowledge_answer"]}


def suggest_for(case_id, **upstream_changes):
    """第 4 步的測試測的是規則版：指定 method=rule_baseline（AI 版的測試在 test_agent.py）。"""
    act_as("supervisor_a")
    return client.post(f"/api/v1/cases/{case_id}/decision-suggestions",
                       json={**register_upstream(case_id, **upstream_changes), "method": "rule_baseline"})


def create_draft_from(case_id, suggestion, actor_id="system_agent"):
    """把規則版的建議直接帶入工單草稿（固定表單）。"""
    act_as(actor_id)
    return client.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key_header(), json={
        "decision_suggestion_id": suggestion["decision_suggestion_id"],
        "title": suggestion["suggested_title"],
        "priority": suggestion["suggested_priority"],
        "description": suggestion["description"],
        "recommended_actions": suggestion["suggested_actions"],
        "safety_notes": suggestion["safety_notes"],
    })


def test_decision_suggestion_uses_rule_baseline():
    """決策建議由規則版產生：回 200、一定要人工確認；引用了哪些上游紀錄和版本都附上（docs/05 第 5.2、7 節）。"""
    case_id = new_case()
    response = suggest_for(case_id)
    assert response.status_code == 200, response.text
    body = response.json()
    envelope = SuccessEnvelope.model_validate(body)
    assert envelope.case_id == case_id
    assert envelope.needs_human_review is True
    assert envelope.model_version == "rule-baseline-v1"
    assert (envelope.data["suggested_priority"], envelope.data["method"]) == ("high", "rule_baseline")
    assert envelope.data["decision_suggestion_id"] and envelope.data["suggested_actions"]
    assert {ref["record_type"] for ref in body["evidence"]} == {"intake", "fault_analysis", "knowledge_answer"}


def test_decision_suggestion_access_and_other_case_ids():
    """技師不能看決策建議（403）；找不到案件回 404；拿別的案件的紀錄 ID 來用，也當作找不到（404，docs/06 第 5.2 節）。"""
    case_id = new_case()
    request = register_upstream(case_id)
    act_as("technician_a")
    assert client.post(f"/api/v1/cases/{case_id}/decision-suggestions", json=request).status_code == 403
    act_as("supervisor_a")
    assert client.post(f"/api/v1/cases/{uuid4()}/decision-suggestions", json=request).status_code == 404
    other_case = new_case()
    assert client.post(f"/api/v1/cases/{other_case}/decision-suggestions", json=request).status_code == 404


def test_system_agent_can_submit_decision_suggestions():
    """AI（system_agent）可以提交無副作用的建議，再用它建立草稿（docs/06 第 3 節）；報修者不行。"""
    case_id = new_case()
    request = register_upstream(case_id)
    act_as("system_agent")
    response = client.post(f"/api/v1/cases/{case_id}/decision-suggestions", json=request)
    assert response.status_code == 200, response.text
    act_as("reporter_a")
    assert client.post(f"/api/v1/cases/{case_id}/decision-suggestions", json=request).status_code == 403


def test_rule_baseline_flow_from_suggestion_to_closed():
    """規則版整條流程：規則產生建議 → 系統用建議帶入草稿 → 主管核准 → 指派 → 技師作業、送驗 → 主管結案（tasks/M5 第 4 步）。"""
    case_id = new_case()
    suggestion = suggest_for(case_id).json()["data"]
    draft = create_draft_from(case_id, suggestion)
    assert draft.status_code == 201, draft.text
    data = draft.json()["data"]
    assert (data["priority"], data["decision_suggestion_id"]) == ("high", suggestion["decision_suggestion_id"])
    assert data["created_by"] == "system_agent"

    work_order_id, version = data["work_order_id"], data["version"]
    for action, actor_id, next_state in HAPPY_PATH:
        response = do(work_order_id, action, actor_id, version, **FIELDS.get(action, {}))
        assert response.status_code == 200, response.text
        assert response.json()["data"]["case_state"] == next_state
        version = response.json()["data"]["version"]

    actions = [event["action"] for event in audit_events(work_order_id)]
    assert actions[:2] == ["decision_suggestion", "create_draft"]
    assert actions[-1] == "verify_and_close"


def test_low_confidence_warning_is_shown_on_the_draft():
    """上游信心不足：建議和草稿上都要有醒目的警告，主管看得到（docs/05 第 10 節）。"""
    case_id = new_case()
    suggestion = suggest_for(case_id, low_confidence=True).json()
    assert suggestion["status"] == "needs_review"
    assert "low_confidence" in suggestion["data"]["warning_codes"]

    draft = create_draft_from(case_id, suggestion["data"])
    assert draft.status_code == 201, draft.text
    assert draft.json()["warnings"], "草稿上也要看得到警告"
    assert "low_confidence" in draft.json()["data"]["warning_codes"]


def test_draft_with_unknown_suggestion_returns_404():
    """草稿引用了找不到、或別的案件的決策建議，回 404。"""
    case_id = new_case()
    suggestion = suggest_for(case_id).json()["data"]
    assert create_draft_from(new_case(), suggestion).status_code == 404
    assert create_draft_from(case_id, {**suggestion, "decision_suggestion_id": str(uuid4())}).status_code == 404


# ---------- 第 3 步：資料庫、防重複送出、同時操作 ----------

def test_mutations_require_idempotency_key():
    """會改資料的請求沒帶 Idempotency-Key，回 400（docs/05 第 5.1 節）。"""
    _, work_order_id, version = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    act_as("supervisor_a")
    assert client.post(f"/api/v1/cases/{new_case()}/work-order-drafts", json=DRAFT_REQUEST).status_code == 400
    assert client.patch(f"/api/v1/work-orders/{work_order_id}/draft",
                        json={"expected_version": version, "title": "改標題", "edit_reason": "測試"}).status_code == 400
    assert client.post(f"/api/v1/work-orders/{work_order_id}/actions",
                       json={"action": "approve", "expected_version": version}).status_code == 400


def test_same_key_twice_creates_one_work_order():
    """同一個 key 送兩次建立草稿：兩次都回 201、拿到同一個結果，實際只做一次（情境 M5-CON-001）。"""
    case_id = new_case()
    first = create_draft(case_id, actor_id="system_agent", key="K1")
    again = create_draft(case_id, actor_id="system_agent", key="K1")
    assert (first.status_code, again.status_code) == (201, 201)
    assert again.json()["data"] == first.json()["data"]
    assert again.json()["request_id"] == first.json()["request_id"], "重送拿到的是第一次的結果"
    assert [event["action"] for event in audit_events(first.json()["data"]["work_order_id"])] == ["create_draft"]


def test_retry_with_same_key_does_the_action_once():
    """斷線重試：同一個 key 再送一次指派，回同樣的結果，版本只加一次（情境 M5-CON-003、004）。"""
    _, work_order_id, version = work_order_in("APPROVED")
    first = do(work_order_id, "assign", "supervisor_a", version, key="K1", **FIELDS["assign"])
    again = do(work_order_id, "assign", "supervisor_a", version, key="K1", **FIELDS["assign"])
    assert (first.status_code, again.status_code) == (200, 200)
    assert again.json()["data"]["version"] == version + 1
    assert [event["action"] for event in audit_events(work_order_id)].count("assign") == 1


def test_same_key_for_a_different_request_returns_409():
    """同一個 key 拿去送不一樣的內容，回 409，不會執行。"""
    _, work_order_id, version = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    assert do(work_order_id, "approve", "supervisor_a", version, key="K1").status_code == 200
    response = do(work_order_id, "reject", "supervisor_a", version + 1, key="K1", **FIELDS["reject"])
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def run_at_the_same_time(*senders):
    """讓幾個請求「同時」送出（用 Barrier 讓它們一起起跑），回傳各自的 HTTP 狀態碼。"""
    barrier = threading.Barrier(len(senders))
    codes = [None] * len(senders)

    def worker(index, send):
        barrier.wait()
        codes[index] = send().status_code

    threads = [threading.Thread(target=worker, args=(index, send)) for index, send in enumerate(senders)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return codes


def logged_in_browser(account_id):
    """用真的 Demo 登入開一個「瀏覽器」；兩個人同時操作時，各自有自己的登入。"""
    from app.main import app

    browser = TestClient(app)
    browser.post("/api/v1/demo/session", json={"account_id": account_id})
    return browser


def test_two_supervisors_approving_at_once_only_one_wins():
    """兩位主管同時核准同一張工單：一個成功、另一個回 409，只核准一次（情境 M5-CON-002）。"""
    _, work_order_id, version = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    a, b = logged_in_browser("supervisor_a"), logged_in_browser("supervisor_b")
    url = f"/api/v1/work-orders/{work_order_id}/actions"
    body = {"action": "approve", "expected_version": version}
    codes = run_at_the_same_time(
        lambda: a.post(url, json=body, headers=key_header()),
        lambda: b.post(url, json=body, headers=key_header()),
    )
    assert sorted(codes) == [200, 409]
    assert [event["action"] for event in audit_events(work_order_id)].count("approve") == 1


def test_two_drafts_at_once_make_only_one_work_order():
    """兩個不同 key 的建立草稿同時送達：一個 201、一個 409，只有一張工單，不會 500（情境 M5-CON-006）。"""
    case_id = new_case()
    act_as("system_agent")
    url = f"/api/v1/cases/{case_id}/work-order-drafts"
    request = {**DRAFT_REQUEST, "evidence_refs": [own_record(case_id)]}
    codes = run_at_the_same_time(
        lambda: client.post(url, json=request, headers=key_header()),
        lambda: client.post(url, json=request, headers=key_header()),
    )
    assert sorted(codes) == [201, 409]
    act_as("supervisor_a")
    assert len(client.get(f"/api/v1/cases/{case_id}/work-orders").json()["data"]["work_orders"]) == 1


def test_state_and_audit_are_saved_together_or_not_at_all(monkeypatch):
    """寫稽核紀錄時出錯，狀態也不能改：整個交易復原，不會「狀態改了但沒有紀錄」（docs/05 第 10 節）。"""
    _, work_order_id, version = work_order_in("PENDING_SUPERVISOR_APPROVAL")
    original = store._record

    def broken_record(conn, case_id, work_order, action, *args, **kwargs):
        if action == "approve":
            raise RuntimeError("假裝資料庫在寫稽核紀錄時出錯")
        return original(conn, case_id, work_order, action, *args, **kwargs)

    monkeypatch.setattr(store, "_record", broken_record)
    with pytest.raises(RuntimeError):
        do(work_order_id, "approve", "supervisor_a", version)
    monkeypatch.setattr(store, "_record", original)

    act_as("supervisor_a")
    order = client.get(f"/api/v1/work-orders/{work_order_id}").json()["data"]
    assert (order["case_state"], order["version"]) == ("PENDING_SUPERVISOR_APPROVAL", version)
    assert "approve" not in [event["action"] for event in audit_events(work_order_id)]


def test_work_orders_and_audit_are_stored_in_the_database(use_test_database):
    """工單、狀態變化、稽核紀錄都真的存在資料庫裡，重開伺服器也還在。"""
    case_id, _, _ = work_order_in("ASSIGNED")
    with psycopg.connect(use_test_database) as conn:
        state = conn.execute("SELECT state FROM cases WHERE case_id = %s", (case_id,)).fetchone()[0]
        work_orders = conn.execute("SELECT count(*) FROM work_orders WHERE case_id = %s", (case_id,)).fetchone()[0]
        transitions = [row[0] for row in conn.execute(
            "SELECT action FROM state_transitions WHERE case_id = %s ORDER BY created_at", (case_id,))]
        audits = conn.execute("SELECT count(*) FROM audit_logs WHERE case_id = %s", (case_id,)).fetchone()[0]
    assert (state, work_orders) == ("ASSIGNED", 1)
    assert transitions == ["create_draft", "approve", "assign"]
    assert audits == 3


def test_invalid_id_returns_404_not_500():
    """網址裡的 ID 不是 UUID 格式，回 404，不會讓伺服器出錯。"""
    act_as("supervisor_a")
    assert client.get("/api/v1/work-orders/not-a-uuid").status_code == 404
    assert client.get("/api/v1/cases/not-a-uuid/work-orders").status_code == 404


# ---------- 第 8 步：引用的紀錄要查得到、而且屬於同一個案件（docs/06 第 5.2 節、M5-SEC-020） ----------

def record_of(case_id):
    """登記一筆屬於 case_id 的上游紀錄（M3 的故障分析），回傳引用它的 evidence ref。"""
    record_id = str(uuid4())
    upstream.register("fault_analysis", record_id, case_id, {"label": "oa_damper_stuck"}, "rtu-fault-v1.0.0")
    return {"type": "record", "record_type": "fault_analysis", "id": record_id, "version": "rtu-fault-v1.0.0"}


def unknown_record():
    """一筆哪裡都查不到的紀錄（沒登記、共用資料表也沒有）。"""
    return {"type": "record", "record_type": "fault_analysis", "id": str(uuid4()), "version": "rtu-fault-v1.0.0"}


def assert_draft_rejected(case_id, response, reason):
    """建立草稿被擋：回 404（跟找不到一樣），沒有建出工單、狀態不變，案件留下安全紀錄。"""
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "RECORD_NOT_FOUND"
    assert store.require_case(case_id) == "PENDING_ANALYSIS"
    act_as("supervisor_a")
    assert client.get(f"/api/v1/cases/{case_id}/work-orders").json()["data"]["work_orders"] == []
    last = audit.list_for_case(case_id)[-1]
    assert (last["action"], last["attempted_action"], last["reason"]) == (
        "security_rejection", "create_draft", reason)


def test_creating_a_draft_that_cites_another_case_returns_404():
    """建立草稿時引用了別的案件的紀錄：回 404、不透露那筆紀錄在哪個案件，留安全紀錄（docs/06 第 5.2 節）。"""
    case_id, other_case = new_case(), new_case()
    response = create_draft(case_id, evidence_refs=[record_of(other_case)])
    assert_draft_rejected(case_id, response, "EVIDENCE_FROM_ANOTHER_CASE")
    assert other_case not in response.text


def test_creating_a_draft_that_cites_an_unknown_record_returns_404():
    """建立草稿時引用了查不到的紀錄：一樣回 404、留安全紀錄（跟別的案件的紀錄分不出來）。"""
    case_id = new_case()
    response = create_draft(case_id, evidence_refs=[record_of(case_id), unknown_record()])
    assert_draft_rejected(case_id, response, "EVIDENCE_NOT_FOUND")


def test_approving_a_work_order_that_cites_another_case_returns_404():
    """
    核准前再檢查一次：引用的紀錄現在查到屬於別的案件，主管核准回 404（跟找不到一樣），狀態不變，留安全紀錄（M5-SEC-020）。
    建立草稿時就會擋別的案件的紀錄，所以先引用自己案件的紀錄，再把那筆紀錄改成別的案件的（模擬資料後來被改掉）。
    """
    case_id, other_case = new_case(), new_case()
    cited = record_of(case_id)
    data = create_draft(case_id, evidence_refs=[cited]).json()["data"]
    upstream.register("fault_analysis", cited["id"], other_case, {"label": "oa_damper_stuck"}, cited["version"])
    response = do(data["work_order_id"], "approve", "supervisor_a", data["version"])
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "RECORD_NOT_FOUND"
    assert other_case not in response.text  # 不透露那筆紀錄在哪個案件
    assert store.require_case(case_id) == "PENDING_SUPERVISOR_APPROVAL"
    last = audit_events(data["work_order_id"])[-1]
    assert (last["action"], last["attempted_action"], last["reason"]) == (
        "security_rejection", "approve", "EVIDENCE_FROM_ANOTHER_CASE")


def test_approving_a_work_order_whose_cited_record_is_gone_returns_404():
    """核准前引用的紀錄查不到了（例如登記的紀錄在伺服器重開後消失）：一樣回 404、狀態不變、留安全紀錄。"""
    case_id = new_case()
    data = create_draft(case_id, evidence_refs=[record_of(case_id)]).json()["data"]
    upstream.reset()
    response = do(data["work_order_id"], "approve", "supervisor_a", data["version"])
    assert response.status_code == 404, response.text
    assert store.require_case(case_id) == "PENDING_SUPERVISOR_APPROVAL"
    last = audit_events(data["work_order_id"])[-1]
    assert (last["action"], last["attempted_action"], last["reason"]) == (
        "security_rejection", "approve", "EVIDENCE_NOT_FOUND")


def test_approving_a_work_order_that_cites_its_own_case_works():
    """引用的紀錄都屬於這個案件：照常核准。"""
    case_id = new_case()
    data = create_draft(case_id, evidence_refs=[record_of(case_id)]).json()["data"]
    assert do(data["work_order_id"], "approve", "supervisor_a", data["version"]).status_code == 200
