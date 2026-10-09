"""
M1 第 8 步：送出報修走 case_state（INTAKE_DRAFT → PENDING_ANALYSIS），欄位存進共用的 case_inputs，
M5 用 intake_id 讀得到（app/modules/work_order/upstream.py；docs/01 第 4.1 節）。

要用資料庫：本機先 docker compose up -d；沒啟動會跳過，GitHub 自動檢查一定會跑。
    pytest app/modules/intake/tests/test_submit_db.py -q
"""

import pytest

from app.common import audit, case_state, db
from app.modules.intake.store import store
from app.modules.intake.tests.test_router import CONTRACT_TEXT, login, new_case, send
from app.modules.work_order.store import set_case_state
from app.modules.work_order import upstream

pytestmark = pytest.mark.usefixtures("m1_db")


def ready_case(browser):
    """建一個報修資料已經齊全、可以送出的案件。"""
    case_id = new_case(browser)
    response = send(browser, case_id, CONTRACT_TEXT)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["intake_status"] == "ready_to_submit"
    return case_id, response.json()["data"]


def submit(browser, case_id):
    return browser.post(f"/api/v1/cases/{case_id}/intake/submit", json={"confirmed": True})


def test_submit_moves_state_and_saves_fields_for_m5():
    browser = login("reporter_a")
    case_id, draft = ready_case(browser)
    response = submit(browser, case_id)
    assert response.status_code == 200, response.text
    with db.connect() as conn:
        state, site_code = conn.execute("SELECT state, site_code FROM cases WHERE case_id = %s", (case_id,)).fetchone()
        rows = conn.execute("SELECT case_input_id::text, version, data FROM case_inputs WHERE case_id = %s",
                            (case_id,)).fetchall()
    assert state == "PENDING_ANALYSIS"
    fields = response.json()["data"]["fields"]
    assert rows == [(draft["intake_id"], 1, fields)], "case_input_id 是 intake_id；data 只放 data.fields 那一包"
    assert site_code == fields["site_code"]

    record = upstream._find("intake", draft["intake_id"])
    assert (record["case_id"], record["version"]) == (case_id, "intake-v1"), "M5 用 intake_id 讀得到"


def test_submitting_twice_does_not_add_a_version():
    browser = login("reporter_a")
    case_id, _ = ready_case(browser)
    assert submit(browser, case_id).status_code == 200
    assert submit(browser, case_id).status_code == 200
    with db.connect() as conn:
        assert conn.execute("SELECT version FROM case_inputs WHERE case_id = %s", (case_id,)).fetchall() == [(1,)]


def test_incomplete_intake_is_not_saved():
    browser = login("reporter_a")
    case_id = new_case(browser)
    response = submit(browser, case_id)
    assert response.status_code == 409
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM case_inputs WHERE case_id = %s", (case_id,)).fetchone() == (0,)
        assert conn.execute("SELECT state FROM cases WHERE case_id = %s", (case_id,)).fetchone() == ("INTAKE_DRAFT",)


def test_site_removed_from_the_shared_roster_blocks_submit():
    """送出前的名冊檢查讀共用的 sites、assets：名冊拿掉的地點不能送出。"""
    browser = login("reporter_a")
    case_id, draft = ready_case(browser)
    with db.connect() as conn:
        conn.execute("DELETE FROM assets WHERE site_code = %s", (draft["fields"]["site_code"],))
        conn.execute("DELETE FROM sites WHERE site_code = %s", (draft["fields"]["site_code"],))
    response = submit(browser, case_id)
    assert response.status_code == 409
    assert "地點不在名冊" in response.json()["error"]["details"]["submit_blockers"]


# ---------- 追問到上限還缺資料：自動標記；補交：自動切回（組長 10/7：不另開網址，只有報修者本人） ----------

# 每次都答不出來，問到上限（每個欄位最多問 2 次）：地點、設備、安全疑慮都用完
EXHAUSTING_ANSWERS = ["空調不冷"] + ["不知道在哪"] * 8
SUPPLY_TEXT = "桃園一廠 RTU-03，今天早上開始，有點悶，沒有焦味"


def state_of(case_id):
    with db.connect() as conn:
        return conn.execute("SELECT state FROM cases WHERE case_id = %s", (case_id,)).fetchone()[0]


def exhaust(browser, case_id):
    for i, text in enumerate(EXHAUSTING_ANSWERS):
        response = send(browser, case_id, text, f"msg-{i}")
        assert response.status_code == 200, response.text
    return response


def test_exhausted_follow_ups_mark_the_case_as_needing_information():
    browser = login("reporter_a")
    case_id = new_case(browser)
    data = exhaust(browser, case_id).json()["data"]
    assert data["case_state"] == "NEEDS_INFORMATION"
    assert state_of(case_id) == "NEEDS_INFORMATION"
    marked = [e for e in audit.list_for_case(case_id) if e["action"] == "mark_information_missing"]
    assert len(marked) == 1
    assert marked[0]["details"]["missing_fields"] == ["asset_id", "safety_concern", "site_code"], "列出缺哪些欄位"


def test_message_in_needs_information_supplies_and_reopens():
    browser = login("reporter_a")
    case_id = new_case(browser)
    exhaust(browser, case_id)
    supplied = send(browser, case_id, SUPPLY_TEXT, "late")
    assert supplied.status_code == 200, supplied.text
    assert state_of(case_id) == "INTAKE_DRAFT"
    data = supplied.json()["data"]
    assert data["case_state"] == "INTAKE_DRAFT"
    assert data["fields"]["asset_id"] == "RTU-03"
    assert "supply_information" in [e["action"] for e in audit.list_for_case(case_id)]


def test_patch_in_needs_information_also_supplies():
    browser = login("reporter_a")
    case_id = new_case(browser)
    exhaust(browser, case_id)
    assert state_of(case_id) == "NEEDS_INFORMATION"
    response = browser.patch(f"/api/v1/cases/{case_id}/intake",
                             json={"fields": {"site_code": "TY-PLANT-01", "asset_id": "RTU-03"}})
    assert response.status_code == 200, response.text
    assert state_of(case_id) == "INTAKE_DRAFT"


def test_supervisor_cannot_supply_for_the_reporter():
    browser = login("reporter_a")
    case_id = new_case(browser)
    exhaust(browser, case_id)
    response = login("supervisor_a").patch(f"/api/v1/cases/{case_id}/intake", json={"fields": {"impact_level": "low"}})
    assert response.status_code == 403
    assert state_of(case_id) == "NEEDS_INFORMATION"


def test_resubmit_after_supervisor_asks_for_more_bumps_the_version():
    """M5 退回補資料（用 M5 的測試工具布置成 NEEDS_INFORMATION）→ 報修人補 → 再送出：同一筆 case_inputs，version 2。"""
    browser = login("reporter_a")
    case_id, _ = ready_case(browser)
    assert submit(browser, case_id).status_code == 200
    set_case_state(case_id, "NEEDS_INFORMATION")
    assert send(browser, case_id, "現在影響很大，整層都很熱", "more").status_code == 200
    assert state_of(case_id) == "INTAKE_DRAFT"
    assert submit(browser, case_id).status_code == 200
    with db.connect() as conn:
        assert conn.execute("SELECT version FROM case_inputs WHERE case_id = %s", (case_id,)).fetchall() == [(2,)]


# ---------- 組長審 #57：重送的舊訊息不算補交、標記缺資料用最新的草稿、一般訊息也寫稽核紀錄 ----------

def actions(case_id):
    return [e["action"] for e in audit.list_for_case(case_id)]


def test_resent_old_message_is_not_a_supply():
    """NEEDS_INFORMATION 時重送已經收過的訊息（同一個 message_id）：先認出是重複的，不算補交，狀態不變。"""
    browser = login("reporter_a")
    case_id = new_case(browser)
    exhaust(browser, case_id)
    resent = send(browser, case_id, EXHAUSTING_ANSWERS[0], "msg-0")
    assert resent.status_code == 200, resent.text
    assert resent.json()["data"]["case_state"] == "NEEDS_INFORMATION"
    assert state_of(case_id) == "NEEDS_INFORMATION"
    assert "supply_information" not in actions(case_id)


def change_draft_before_marking(monkeypatch, case_id, fields):
    """模擬同時有別的請求：送訊息存好草稿之後、標記缺資料之前，主管改了草稿的欄位（只改第一次）。"""
    real = case_state.transition
    changed = []

    def transition(target, action, *args, **kwargs):
        if action == "mark_information_missing" and not changed:
            changed.append(action)
            with db.connect() as conn, conn.transaction():
                locked = store.lock(conn, case_id)
                locked.draft.apply_manual(fields, "supervisor_a", "supervisor")
                store.save_draft(conn, locked)
        return real(target, action, *args, **kwargs)

    monkeypatch.setattr(case_state, "transition", transition)


def send_until_last_answer(browser, case_id):
    for i, text in enumerate(EXHAUSTING_ANSWERS[:-1]):
        assert send(browser, case_id, text, f"msg-{i}").status_code == 200
    assert state_of(case_id) == "INTAKE_DRAFT"
    return send(browser, case_id, EXHAUSTING_ANSWERS[-1], f"msg-{len(EXHAUSTING_ANSWERS) - 1}")


def test_marking_lists_missing_fields_from_the_latest_draft(monkeypatch):
    """標記前草稿被改了（補上地點）：缺漏欄位照最新的草稿列，不能用送訊息當下那份。"""
    browser = login("reporter_a")
    case_id = new_case(browser)
    change_draft_before_marking(monkeypatch, case_id, {"site_code": "TY-PLANT-01"})
    response = send_until_last_answer(browser, case_id)
    assert response.status_code == 200, response.text
    marked = [e for e in audit.list_for_case(case_id) if e["action"] == "mark_information_missing"]
    assert len(marked) == 1
    assert marked[0]["details"]["missing_fields"] == ["asset_id", "safety_concern"]


def test_not_marked_when_the_latest_draft_is_no_longer_missing(monkeypatch):
    """標記前缺的欄位都被補齊了：照最新的草稿，不標記，狀態留在 INTAKE_DRAFT。"""
    browser = login("reporter_a")
    case_id = new_case(browser)
    change_draft_before_marking(monkeypatch, case_id,
                                {"site_code": "TY-PLANT-01", "asset_id": "RTU-03", "safety_concern": False})
    response = send_until_last_answer(browser, case_id)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["case_state"] == "INTAKE_DRAFT"
    assert state_of(case_id) == "INTAKE_DRAFT"
    assert "mark_information_missing" not in actions(case_id)


def test_message_writes_an_audit_event():
    """一般訊息存檔也寫稽核紀錄：哪則訊息、改了哪些欄位（改前改後）；重送同一則不再寫一次。"""
    browser = login("reporter_a")
    case_id = new_case(browser)
    assert send(browser, case_id, SUPPLY_TEXT, "m-1").status_code == 200
    events = [e for e in audit.list_for_case(case_id) if e["action"] == "add_intake_message"]
    assert len(events) == 1
    assert events[0]["details"] == {"message_id": "m-1"}
    assert (events[0]["before"]["asset_id"], events[0]["after"]["asset_id"]) == (None, "RTU-03")
    assert events[0]["before"].keys() == events[0]["after"].keys(), "只列有改的欄位"

    assert send(browser, case_id, SUPPLY_TEXT, "m-1").status_code == 200
    assert actions(case_id).count("add_intake_message") == 1


def test_supplying_message_is_audited_too():
    """補交的訊息一樣寫訊息的稽核紀錄，跟 supply_information 在同一個交易。"""
    browser = login("reporter_a")
    case_id = new_case(browser)
    exhaust(browser, case_id)
    assert send(browser, case_id, SUPPLY_TEXT, "late").status_code == 200
    recorded = actions(case_id)
    assert recorded.count("add_intake_message") == len(EXHAUSTING_ANSWERS) + 1
    assert recorded[-2:] == ["add_intake_message", "supply_information"]

