"""
M1 第 8 步：送出報修走 case_state（INTAKE_DRAFT → PENDING_ANALYSIS），欄位存進共用的 case_inputs，
M5 用 intake_id 讀得到（app/modules/work_order/upstream.py；docs/01 第 4.1 節）。

要用資料庫：本機先 docker compose up -d；沒啟動會跳過，GitHub 自動檢查一定會跑。
    pytest app/modules/intake/tests/test_submit_db.py -q
"""

import pytest

from app.common import db
from app.modules.intake.tests.test_router import CONTRACT_TEXT, login, new_case, send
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
