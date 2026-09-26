"""
改案件狀態的共用介面｜測試（app/common/case_state.py；docs/06 第 4 節：禁止直接更新 cases.state）

- M1 的 3 個動作都走這裡：送出報修、標記缺少資料（要列出缺哪些欄位）、補交資料
- 一次做完：改狀態、記一筆狀態歷程、寫稽核紀錄（接在同一條雜湊鏈上）
- 主管退回補件的迴圈走得完：M5 退回 → M1 補交、送出 → M5 重新產生草稿（更新同一張工單）
- 被擋下的：狀態不變，並留一筆安全紀錄；報修者動別人的案件回 404，跟找不到的案件一模一樣
- 同一個 Idempotency-Key 重送：回傳第一次的結果，不會再改一次；同一個 key 換了內容回 409
- 要一起存的資料（save）跟狀態改變在同一個交易裡：一邊失敗，兩邊都不算
- M5 工單的動作（核准、指派……）不能走這裡，要用 M5 的 API
- 除了這個介面和 M5 的工單流程，程式裡沒有別的地方直接改 cases.state

需要資料庫在跑（docker compose up -d）；用的是 _test 資料庫。
    pytest tests/common/test_case_state.py -q
"""

import re
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.common import audit, case_state, db
from app.common.auth import DEMO_ACCOUNTS, SYSTEM_AGENT
from app.common.errors import ApiError
from app.main import app

ROOT = Path(__file__).resolve().parents[2]
REPORTER_A, REPORTER_B = DEMO_ACCOUNTS["reporter_a"], DEMO_ACCOUNTS["reporter_b"]


@pytest.fixture(autouse=True)
def clean_start(use_test_database):
    """每個測試都從空的測試資料庫開始。"""


def new_case(state="INTAKE_DRAFT", reporter_id="reporter_a"):
    """建立一個案件，模擬 M1 用報修者的身分建立的。"""
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state, reporter_id, site_code) VALUES (%s, %s, %s, 'TY-OFFICE-01')",
                     (case_id, state, reporter_id))
    return case_id


def move(case_id, action, actor=REPORTER_A, key=None, **details):
    """用共用介面改狀態（M1 的 API 裡會這樣呼叫）。"""
    return case_state.transition(case_id, action, actor, str(uuid4()), module="intake",
                                 idempotency_key=key or str(uuid4()), **details)


def rejected(case_id, action, actor=REPORTER_A, **kwargs):
    """應該被擋下：回傳錯誤（ApiError）。"""
    with pytest.raises(ApiError) as caught:
        move(case_id, action, actor, **kwargs)
    return caught.value


def state_of(case_id):
    with db.connect() as conn:
        return conn.execute("SELECT state FROM cases WHERE case_id = %s", (case_id,)).fetchone()[0]


def transitions_of(case_id):
    with db.connect() as conn:
        return conn.execute("SELECT from_state, to_state, action, actor_id, role FROM state_transitions "
                            "WHERE case_id = %s ORDER BY created_at", (case_id,)).fetchall()


def security_records(case_id):
    return [(module, event) for module, event in audit.list_with_module(case_id)
            if event["action"] == "security_rejection"]


def key():
    return {"Idempotency-Key": str(uuid4())}


# ---------- 走得通的 ----------

def test_submit_intake_changes_state_and_leaves_records():
    """送出報修：INTAKE_DRAFT → PENDING_ANALYSIS，記一筆狀態歷程、一筆 M1 的稽核紀錄。"""
    case_id = new_case()
    result = move(case_id, "submit_intake")
    assert (result["case_id"], result["from_state"], result["to_state"]) == (case_id, "INTAKE_DRAFT", "PENDING_ANALYSIS")
    assert state_of(case_id) == "PENDING_ANALYSIS"
    assert transitions_of(case_id) == [("INTAKE_DRAFT", "PENDING_ANALYSIS", "submit_intake", "reporter_a", "reporter")]
    [(module, event)] = audit.list_with_module(case_id)
    assert (module, event["action"], event["actor_id"], event["role"]) == ("intake", "submit_intake", "reporter_a", "reporter")
    assert (event["before"], event["after"]) == ({"case_state": "INTAKE_DRAFT"}, {"case_state": "PENDING_ANALYSIS"})
    assert event["audit_event_id"] == result["audit_event_id"]


def test_mark_information_missing_records_the_missing_fields():
    """標記缺少資料：INTAKE_DRAFT → NEEDS_INFORMATION，稽核紀錄寫著缺哪些欄位。"""
    case_id = new_case()
    move(case_id, "mark_information_missing", missing_fields=["asset_id", "observed_at"])
    assert state_of(case_id) == "NEEDS_INFORMATION"
    [event] = audit.list_for_case(case_id)
    assert event["details"] == {"missing_fields": ["asset_id", "observed_at"]}


@pytest.mark.parametrize("missing_fields", [None, [], ["  "]], ids=["none", "empty", "blank"])
def test_mark_information_missing_needs_the_missing_fields(missing_fields):
    """沒列出缺哪些欄位：400，狀態不變、沒有任何紀錄（docs/06 第 4 節：要列出缺漏欄位）。"""
    case_id = new_case()
    details = {} if missing_fields is None else {"missing_fields": missing_fields}
    error = rejected(case_id, "mark_information_missing", **details)
    assert (error.status_code, error.code, error.module) == (400, "INVALID_REQUEST", "intake")
    assert state_of(case_id) == "INTAKE_DRAFT"
    assert audit.list_for_case(case_id) == []


def test_supervisor_send_back_loop_can_be_completed():
    """
    主管退回補件的迴圈走得完（docs/06 第 4 節）：
    M1 缺資料 → 補交 → 送出 → M5 建立草稿 → 主管退回補件 → M1 補交 → 送出 → M5 重新產生草稿（同一張工單，版本加一）。
    M1 和 M5 的紀錄接在同一條雜湊鏈上。
    """
    case_id = new_case()
    move(case_id, "mark_information_missing", missing_fields=["asset_id"])
    move(case_id, "supply_information")
    move(case_id, "submit_intake")

    supervisor = TestClient(app)
    assert supervisor.post("/api/v1/demo/session", json={"account_id": "supervisor_a"}).status_code == 200
    draft = supervisor.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key(),
                            json={"title": "檢查 RTU-02 外氣風門", "priority": "high"})
    assert draft.status_code == 201, draft.text
    work_order_id = draft.json()["data"]["work_order_id"]
    back = supervisor.post(f"/api/v1/work-orders/{work_order_id}/actions", headers=key(),
                           json={"action": "request_more_information", "expected_version": 1, "note": "請補設備編號"})
    assert back.status_code == 200, back.text

    move(case_id, "supply_information")
    move(case_id, "submit_intake")
    again = supervisor.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key(),
                            json={"title": "檢查 RTU-02 外氣風門與回授", "priority": "high"})
    assert again.status_code == 200, again.text
    assert (again.json()["data"]["work_order_id"], again.json()["data"]["version"]) == (work_order_id, 3)

    assert [row[2] for row in transitions_of(case_id)] == [
        "mark_information_missing", "supply_information", "submit_intake", "create_draft",
        "request_more_information", "supply_information", "submit_intake", "create_draft"]
    events = audit.list_with_module(case_id)
    assert {module for module, _ in events} == {"intake", "work_order_decision"}
    assert audit.verify_chain([event for _, event in events])


# ---------- 擋下的 ----------

def test_reporter_cannot_touch_someone_elses_case():
    """
    報修者 B 動報修者 A 的案件：404，跟找不到的案件一模一樣（不透露案件存不存在）；
    狀態不變，那個案件留一筆安全紀錄（誰想做什麼、為什麼被擋）。
    """
    case_id = new_case(reporter_id="reporter_a")
    error = rejected(case_id, "submit_intake", REPORTER_B)
    missing = rejected(str(uuid4()), "submit_intake", REPORTER_B)
    assert (error.status_code, error.code, error.message) == (missing.status_code, missing.code, missing.message)
    assert (error.status_code, error.code, error.module) == (404, "CASE_NOT_FOUND", "intake")
    assert state_of(case_id) == "INTAKE_DRAFT"
    [(module, record)] = security_records(case_id)
    assert (module, record["actor_id"], record["attempted_action"], record["reason"]) == (
        "intake", "reporter_b", "submit_intake", "NOT_CASE_REPORTER")
    assert (record["before"], record["after"]) == ({"case_state": "INTAKE_DRAFT"}, {"case_state": "INTAKE_DRAFT"})


def test_unknown_or_malformed_case_is_404():
    """找不到的案件、格式不對的編號：404（沒有案件可以掛紀錄，所以不留紀錄）。"""
    assert rejected(str(uuid4()), "submit_intake").status_code == 404
    assert rejected("not-a-uuid", "submit_intake").status_code == 404


def test_wrong_state_is_409_with_a_security_record():
    """狀態不對（例如還在等補資料就送出）：409，狀態不變，留一筆安全紀錄。"""
    case_id = new_case("NEEDS_INFORMATION")
    error = rejected(case_id, "submit_intake")
    assert (error.status_code, error.code) == (409, "INVALID_TRANSITION")
    assert state_of(case_id) == "NEEDS_INFORMATION"
    [(_, record)] = security_records(case_id)
    assert (record["attempted_action"], record["reason"]) == ("submit_intake", "INVALID_TRANSITION")


@pytest.mark.parametrize("account_id", ["supervisor_a", "technician_a", "auditor", "admin", "system_agent"])
def test_only_the_reporter_can_do_m1_actions(account_id):
    """只有報修者本人可以做：主管、技師、稽核、Demo 管理、AI 都是 403，狀態不變，留安全紀錄。"""
    actor = SYSTEM_AGENT if account_id == "system_agent" else DEMO_ACCOUNTS[account_id]
    case_id = new_case()
    error = rejected(case_id, "submit_intake", actor)
    assert (error.status_code, error.code) == (403, "FORBIDDEN")
    assert state_of(case_id) == "INTAKE_DRAFT"
    assert len(security_records(case_id)) == 1


@pytest.mark.parametrize("action", ["create_draft", "approve", "assign", "verify_and_close"])
def test_work_order_actions_must_use_the_m5_api(action):
    """M5 工單的動作不能走這裡（會跳過工單的版本檢查、核准前檢查），要用 M5 的 API。"""
    case_id = new_case("PENDING_SUPERVISOR_APPROVAL")
    with pytest.raises(ValueError):
        move(case_id, action, DEMO_ACCOUNTS["supervisor_a"])
    assert state_of(case_id) == "PENDING_SUPERVISOR_APPROVAL"
    assert audit.list_for_case(case_id) == []


# ---------- 重送 ----------

def test_same_idempotency_key_returns_the_first_result():
    """同一個 Idempotency-Key 重送：回傳第一次的結果，不會再改一次（狀態歷程、稽核紀錄都只有一筆）。"""
    case_id = new_case()
    first = move(case_id, "submit_intake", key="submit-1")
    again = move(case_id, "submit_intake", key="submit-1")
    assert again == first
    assert len(transitions_of(case_id)) == 1
    assert len(audit.list_for_case(case_id)) == 1


def test_same_key_with_a_different_request_is_rejected():
    """同一個 key 換了內容：409，不會照做。"""
    case_id = new_case()
    move(case_id, "mark_information_missing", key="missing-1", missing_fields=["asset_id"])
    error = rejected(case_id, "mark_information_missing", key="missing-1", missing_fields=["observed_at"])
    assert (error.status_code, error.code) == (409, "IDEMPOTENCY_KEY_REUSED")
    [event] = audit.list_for_case(case_id)
    assert event["details"] == {"missing_fields": ["asset_id"]}


# ---------- 一起存的資料 ----------

def supply(case_id, save, key=None):
    return case_state.transition(case_id, "supply_information", REPORTER_A, str(uuid4()), module="intake",
                                 idempotency_key=key or str(uuid4()), save=save)


def intake_count(case_id):
    with db.connect() as conn:
        return conn.execute("SELECT count(*) FROM case_inputs WHERE case_id = %s", (case_id,)).fetchone()[0]


def test_save_runs_in_the_same_transaction():
    """補交資料時，M1 的新報修內容跟狀態改變一起存；save 回傳的東西放在結果裡，重送時也一樣、不會再存一次。"""
    case_id, input_id = new_case("NEEDS_INFORMATION"), str(uuid4())

    def save(conn):
        conn.execute("INSERT INTO case_inputs (case_input_id, case_id, version, data) VALUES (%s, %s, 2, '{}')",
                     (input_id, case_id))
        return {"case_input_id": input_id, "version": 2}

    result = supply(case_id, save, key="supply-1")
    assert result["saved"] == {"case_input_id": input_id, "version": 2}
    assert state_of(case_id) == "INTAKE_DRAFT"
    assert supply(case_id, save, key="supply-1") == result
    assert intake_count(case_id) == 1


def test_if_save_fails_nothing_changes():
    """save 出錯：狀態不變、資料沒存、沒有紀錄（要嘛都成功，要嘛都不算）；錯誤照原樣回給呼叫的人。"""
    case_id = new_case("NEEDS_INFORMATION")

    def save(conn):
        conn.execute("INSERT INTO case_inputs (case_input_id, case_id, data) VALUES (%s, %s, '{}')",
                     (str(uuid4()), case_id))
        raise ApiError(400, "INVALID_REQUEST", "補交的資料格式不對", module="intake")

    with pytest.raises(ApiError) as caught:
        supply(case_id, save)
    assert caught.value.message == "補交的資料格式不對"
    assert state_of(case_id) == "NEEDS_INFORMATION"
    assert intake_count(case_id) == 0
    assert audit.list_for_case(case_id) == []


def test_save_does_not_run_when_the_transition_is_rejected():
    """狀態不對被擋下時，save 不會執行。"""
    case_id = new_case("INTAKE_DRAFT")
    ran = []
    with pytest.raises(ApiError):
        supply(case_id, lambda conn: ran.append(True))
    assert ran == []


# ---------- 沒有別的地方直接改狀態 ----------

def test_no_other_code_updates_case_state_directly():
    """
    app/ 裡只有這個共用介面寫 UPDATE cases SET state（M5 的工單流程也透過它）。要改狀態，用 case_state.transition。
    （M5 的 set_case_state 是測試、展示用來模擬「M1 把案件送過來」的，不是改狀態的流程。）
    """
    pattern = re.compile(r"UPDATE\s+cases\s+SET\b[^;\"']*\bstate\s*=", re.IGNORECASE)
    allowed = ROOT / "app" / "common" / "case_state.py"
    offenders = [str(path.relative_to(ROOT)) for path in (ROOT / "app").rglob("*.py")
                 if path != allowed and pattern.search(path.read_text(encoding="utf-8"))]
    assert not offenders, f"這些檔案直接改了 cases.state，請改用 app/common/case_state.py：{offenders}"
    assert pattern.search(allowed.read_text(encoding="utf-8"))
