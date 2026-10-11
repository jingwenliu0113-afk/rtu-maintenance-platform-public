"""
M5 工單流程｜狀態通知（第 8 步：docs/05 第 8 節、docs/06 第 7 節）

- 案件狀態改變時，M5 在共用的 notifications 表放一筆「待送」的通知，交給 M1 的 LINE 功能發送；M5 自己不送 LINE
- 送到 LINE 的只有三格：案件代碼、簡化狀態、內部連結；簡化狀態只能是固定的幾句，不帶工單內容、設備、人名或 case_id
- 報修者看得到的狀態沒變就不再送一次（例如「等待主管核准」變成「已核准」，對報修者都是「已受理，等待安排維修」）
- 被擋下的操作、同一個 Idempotency-Key 重送：不會多出通知
- 沒有案件代碼的案件（沒經過 M1 建立，例如測試或展示資料）：不放通知，工單流程照常
- 通知送不出去（M1 標成 failed）也不影響工單流程；那一筆留著讓 M1 重試

需要資料庫在跑（docker compose up -d）；用的是 _test 資料庫。
    pytest app/modules/work_order/tests/test_notifications.py -q
"""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common import db
from app.common.auth import DEMO_ACCOUNTS, current_actor, install_demo_login
from app.common.errors import register_error_handlers
from app.modules.work_order import notifications, state_machine, upstream
from app.modules.work_order.router import router
from app.modules.work_order.tests.conftest import own_record

m5_app = FastAPI()
register_error_handlers(m5_app)
install_demo_login(m5_app)
m5_app.include_router(router)
client = TestClient(m5_app)

CASE_CODE = "K7Q2M9"
LINK = f"/demo/intake?case_code={CASE_CODE}"
DRAFT = {
    "title": "檢查 RTU-02 外氣風門作動",
    "priority": "high",
    "description": "故障分析判斷外氣風門卡在全開",
    "recommended_actions": ["確認命令與回授", "檢查致動器連結與機械阻塞"],
    "safety_notes": ["依現場 SOP 隔離設備後再檢查"],
    "evidence_refs": [{"type": "record", "record_type": "fault_analysis",
                       "id": "55555555-5555-4555-8555-555555555555", "version": "rtu-fault-v1.0.0"}],
}
FIELDS = {
    "request_more_information": {"note": "請補上設備畫面照片"},
    "reject": {"note": "現場已自行排除，不需要派工"},
    "return_to_work": {"note": "風門還是卡住，請再檢查"},
    "assign": {"assignee_id": "technician_a"},
    "submit_for_verification": {"completion": {"work_summary": "更換外氣風門致動器連桿",
                                               "checklist_results": [{"item": "隔離電源後才施工", "passed": True}],
                                               "attachments": [], "technician_note": "已連續測試三次開關"}},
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
    m5_app.dependency_overrides[current_actor] = lambda: DEMO_ACCOUNTS[actor_id]


def new_case(case_code=CASE_CODE):
    """模擬 M1 建好的案件：已經送到「等待分析」，有案件代碼。"""
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state, case_code) VALUES (%s, 'PENDING_ANALYSIS', %s)",
                     (case_id, case_code))
    return case_id


def create_draft(case_id, key=None):
    """建立草稿，引用這個案件自己的一筆紀錄（引用的紀錄要查得到、屬於這個案件）。"""
    act_as("supervisor_a")
    return client.post(f"/api/v1/cases/{case_id}/work-order-drafts",
                       json={**DRAFT, "evidence_refs": [own_record(case_id)]},
                       headers={"Idempotency-Key": key or str(uuid4())})


def do(work_order_id, action, actor_id, version):
    act_as(actor_id)
    return client.post(f"/api/v1/work-orders/{work_order_id}/actions",
                       json={"action": action, "expected_version": version, **FIELDS.get(action, {})},
                       headers={"Idempotency-Key": str(uuid4())})


def work_order_in(case_id, state):
    """建立草稿，照正常流程走到指定的狀態。回傳 (work_order_id, 目前版本)。"""
    data = create_draft(case_id).json()["data"]
    work_order_id, version, current = data["work_order_id"], data["version"], data["case_state"]
    for action, actor_id, _ in HAPPY_PATH:
        if current == state:
            break
        response = do(work_order_id, action, actor_id, version)
        assert response.status_code == 200, response.text
        version, current = response.json()["data"]["version"], response.json()["data"]["case_state"]
    assert current == state
    return work_order_id, version


def queued(case_id):
    """這個案件放進通知表的通知（照時間順序）：(案件代碼, 簡化狀態, 內部連結, 送達狀態, 試過幾次)。"""
    with db.connect() as conn:
        return conn.execute("SELECT case_code, status_label, link, delivery_status, attempts FROM notifications "
                            "WHERE case_id = %s ORDER BY created_at", (case_id,)).fetchall()


def labels(case_id):
    return [row[1] for row in queued(case_id)]


# ---------- 正常流程 ----------

def test_each_status_change_is_queued_for_line():
    """走完整條流程：報修者看得到的狀態每變一次，就有一筆待送的通知；核准前後都是「等待安排維修」，只送一次。"""
    case_id = new_case()
    work_order_in(case_id, "CLOSED")
    assert queued(case_id) == [(CASE_CODE, label, LINK, "queued", 0) for label in
                               ["已受理，等待安排維修", "已安排技師", "維修中", "維修完成，確認中", "已結案"]]


def test_notification_has_no_work_order_details():
    """通知裡只有代碼、固定的簡化狀態、只帶代碼的內部連結：沒有工單內容、設備、人名、case_id（docs/06 第 7 節）。"""
    case_id = new_case()
    work_order_id, _ = work_order_in(case_id, "CLOSED")
    for case_code, label, link, *_ in queued(case_id):
        assert label in notifications.STATUS_LABELS.values()
        text = case_code + label + link
        for detail in (case_id, work_order_id, DRAFT["title"], DRAFT["description"], "RTU", "風門",
                       "supervisor_a", "technician_a", DEMO_ACCOUNTS["supervisor_a"].display_name,
                       DEMO_ACCOUNTS["technician_a"].display_name):
            assert detail not in text, f"通知裡出現了不該有的內容：{detail}"


def test_every_state_m5_moves_to_has_a_label():
    """M5 會把案件改成的每一個狀態，都有對應的簡化狀態，不會漏送。"""
    targets = {after for action, (_, after, _) in state_machine.RULES.items()
               if action not in state_machine.INTAKE_ACTIONS}
    assert targets <= set(notifications.STATUS_LABELS)


@pytest.mark.parametrize("action, label", [
    ("request_more_information", "需要補充資料"),
    ("reject", "不安排維修，案件結束"),
])
def test_supervisor_decision_before_approval_is_queued(action, label):
    """主管要求補資料、或拒絕派工，報修者都會收到。"""
    case_id = new_case()
    work_order_id, version = work_order_in(case_id, "PENDING_SUPERVISOR_APPROVAL")
    assert do(work_order_id, action, "supervisor_a", version).status_code == 200
    assert labels(case_id) == ["已受理，等待安排維修", label]


def test_rework_is_queued_again():
    """驗收不過、退回重做：狀態回到「維修中」，報修者會再收到一次。"""
    case_id = new_case()
    work_order_id, version = work_order_in(case_id, "PENDING_VERIFICATION")
    assert do(work_order_id, "return_to_work", "supervisor_a", version).status_code == 200
    assert labels(case_id)[-2:] == ["維修完成，確認中", "維修中"]


# ---------- 不該多出通知的時候 ----------

def test_resent_request_is_queued_once():
    """同一個 Idempotency-Key 重送：回傳第一次的結果，通知也不會多一筆。"""
    case_id = new_case()
    key = str(uuid4())
    assert create_draft(case_id, key=key).status_code == 201
    assert create_draft(case_id, key=key).status_code == 201
    assert labels(case_id) == ["已受理，等待安排維修"]


def test_blocked_action_is_not_queued():
    """被擋下的操作（角色不對 403、狀態不對 409）沒有改到狀態，也不會有通知。"""
    case_id = new_case()
    work_order_id, version = work_order_in(case_id, "PENDING_SUPERVISOR_APPROVAL")
    assert do(work_order_id, "approve", "technician_a", version).status_code == 403
    assert do(work_order_id, "verify_and_close", "supervisor_a", version).status_code == 409
    assert labels(case_id) == ["已受理，等待安排維修"]


def test_case_without_code_is_not_queued():
    """沒有案件代碼的案件（沒經過 M1 建立，例如測試或展示資料）不放通知，工單流程照常走完。"""
    case_id = new_case(case_code=None)
    work_order_in(case_id, "CLOSED")
    assert queued(case_id) == []


# ---------- 送不出去的時候 ----------

def test_failed_delivery_does_not_block_work_orders():
    """通知送不出去（M1 標成 failed、記下原因）時，工單流程照常；那一筆留著讓 M1 重試，新的狀態照樣排進來。"""
    case_id = new_case()
    work_order_id, version = work_order_in(case_id, "APPROVED")
    with db.connect() as conn:
        conn.execute("UPDATE notifications SET delivery_status = 'failed', attempts = 1, last_error = 'LINE 連不上' "
                     "WHERE case_id = %s", (case_id,))
    assert do(work_order_id, "assign", "supervisor_a", version).status_code == 200
    assert [(label, status, attempts) for _, label, _, status, attempts in queued(case_id)] == [
        ("已受理，等待安排維修", "failed", 1), ("已安排技師", "queued", 0)]
