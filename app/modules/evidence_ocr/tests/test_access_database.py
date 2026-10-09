"""
M2 權限接上真的資料庫的測試：案件權限真的是問共用的 cases.get_case_view（組長 10/5 第 5 點）。

其他 M2 測試用 conftest.py 的假案件清單；這裡用到 use_test_database，conftest 就不換，
所以走的是真的 get_case_view → PostgreSQL。
本機沒有啟動資料庫時跳過；GitHub 的自動檢查有資料庫（REQUIRE_DATABASE），一定會跑。

    pytest app/modules/evidence_ocr/tests/test_access_database.py -q
"""

import json
from uuid import uuid4

import pytest

from app.common import db
from app.modules.evidence_ocr import evidence_store
from app.modules.evidence_ocr.tests.m2_images import png_bytes
from app.modules.evidence_ocr.tests.test_router import assert_error, login


@pytest.fixture(autouse=True)
def database(use_test_database, tmp_path, monkeypatch):
    """每個測試都用全新的測試資料庫，上傳的圖存到暫存資料夾。"""
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")


def new_case(state="PENDING_ANALYSIS", reporter_id="reporter_a", assignee_id=None) -> str:
    """在資料庫建立一個案件（模擬 M1 建立的）；有給技師就再建立一張指派給他的工單（模擬 M5）。"""
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state, reporter_id, site_code) VALUES (%s, %s, %s, 'TY-PLANT-01')",
                     (case_id, state, reporter_id))
        if assignee_id:
            conn.execute("INSERT INTO work_orders (work_order_id, case_id, created_by, data) VALUES (%s, %s, %s, %s)",
                         (str(uuid4()), case_id, "supervisor_a", json.dumps({"assignee_id": assignee_id})))
    return case_id


def upload(account_id, case_id):
    return login(account_id).post(f"/api/v1/cases/{case_id}/evidence/images",
                                  files={"file": ("panel.png", png_bytes(), "image/png")})


def test_reporter_uploads_only_to_own_case_in_database():
    case_id = new_case(reporter_id="reporter_a")
    assert upload("reporter_a", case_id).status_code == 201
    assert_error(upload("reporter_b", case_id), 404, "CASE_NOT_FOUND")


def test_technician_uploads_only_to_assigned_case_in_database():
    case_id = new_case(state="IN_PROGRESS", assignee_id="technician_a")
    assert upload("technician_a", case_id).status_code == 201
    assert_error(upload("technician_b", case_id), 404, "CASE_NOT_FOUND")


def test_case_that_does_not_exist_in_database():
    assert_error(upload("supervisor_a", str(uuid4())), 404, "CASE_NOT_FOUND")


def test_closed_case_in_database_cannot_take_photos():
    assert_error(upload("supervisor_a", new_case(state="CLOSED")), 409, "CASE_CLOSED")
