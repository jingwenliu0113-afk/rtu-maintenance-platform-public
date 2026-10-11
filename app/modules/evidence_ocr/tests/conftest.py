"""
M2 測試共用的設定（pytest 會自動讀這個檔案）。

案件權限（access.lookup_case）平常要問資料庫（共用的 cases.get_case_view）。
大部分 M2 測試只想測「M2 自己的規則」，不想每台電腦都要開資料庫，所以這裡換成一份固定的假案件清單，
判斷規則照 cases.get_case_view 的寫法：

    主管、稽核：全部案件；報修者：自己報修的案件；技師：工單指派給自己的案件；
    看不到 → 404 CASE_NOT_FOUND（跟不存在一樣）；Demo 管理 → 403。

案件權限真的問資料庫的測試在 test_access_database.py。

第 8 步起照片資料存在共用資料庫，所以會上傳、辨識、覆核、讀照片的測試（PHOTO_TEST_MODULES）一律用測試資料庫
（use_test_database）：每個測試開始前清空，再把上面的假案件真的放進 cases 表（evidence 有外鍵要對得上）。
本機沒開資料庫時這些測試跳過；GitHub 的自動檢查一定會跑（組長 10/10：CI 的資料庫測試不能跳過）。
"""

import json
from uuid import uuid4

import pytest

from app.common import db
from app.common.errors import ApiError
from app.modules.evidence_ocr import access, evidence_db

# 會碰到照片資料（evidence_store）的測試檔
PHOTO_TEST_MODULES = frozenset({
    "test_access", "test_evaluation_page", "test_evidence_flow", "test_evidence_store", "test_fallbacks", "test_improved",
    "test_manual_screen", "test_ocr_concurrency", "test_pages", "test_review", "test_review_concurrency",
    "test_review_display", "test_router",
})

# 假案件：case_id → 狀態、報修者、被指派的技師
CASE_OF_REPORTER_A = "11111111-1111-4111-8111-111111111111"     # 也是 Golden Case 假資料的案件
CASE_FLOW = "33333333-3333-4333-8333-333333333333"              # test_evidence_flow.py 用的案件
CASE_OTHER_OF_REPORTER_A = "44444444-4444-4444-8444-444444444444"   # test_evidence_flow.py 的「另一個案件」
CASE_OF_REPORTER_B = "88888888-8888-4888-8888-888888888888"
CASE_ASSIGNED_TO_TECH_A = "55555555-5555-4555-8555-555555555555"
CASE_CLOSED = "66666666-6666-4666-8666-666666666666"
CASE_REJECTED = "77777777-7777-4777-8777-777777777777"

FAKE_CASES = {
    CASE_OF_REPORTER_A: {"state": "PENDING_ANALYSIS", "reporter_id": "reporter_a", "assignee_id": None},
    CASE_FLOW: {"state": "PENDING_ANALYSIS", "reporter_id": "reporter_a", "assignee_id": None},
    CASE_OTHER_OF_REPORTER_A: {"state": "INTAKE_DRAFT", "reporter_id": "reporter_a", "assignee_id": None},
    CASE_OF_REPORTER_B: {"state": "INTAKE_DRAFT", "reporter_id": "reporter_b", "assignee_id": None},
    CASE_ASSIGNED_TO_TECH_A: {"state": "IN_PROGRESS", "reporter_id": "reporter_a", "assignee_id": "technician_a"},
    CASE_CLOSED: {"state": "CLOSED", "reporter_id": "reporter_a", "assignee_id": None},
    CASE_REJECTED: {"state": "REJECTED", "reporter_id": "reporter_a", "assignee_id": None},
}


def fake_lookup_case(case_id, actor):
    """照 cases.get_case_view 的規則，從 FAKE_CASES 回答「這個人看不看得到這個案件」。"""
    if actor.role == "admin":
        raise ApiError(403, "FORBIDDEN", "這個角色不能查看案件", module=access.MODULE)
    case = FAKE_CASES.get(case_id)
    visible = case is not None and (
        actor.role in ("supervisor", "auditor")
        or (actor.role == "reporter" and case["reporter_id"] == actor.actor_id)
        or (actor.role == "technician" and case["assignee_id"] == actor.actor_id))
    if not visible:
        raise ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=access.MODULE)
    if actor.role == "reporter":            # 報修者只看得到非敏感的狀態（跟 get_case_view 一樣）
        return {"case_id": case_id, "state": case["state"], "created_at": "2026-10-05T01:00:00+00:00",
                "updated_at": "2026-10-05T01:00:00+00:00"}
    return {"case_id": case_id, "case_code": f"RTU-{case_id[:4]}", "state": case["state"],
            "reporter_id": case["reporter_id"], "site_code": "TY-PLANT-01",
            "created_at": "2026-10-05T01:00:00+00:00", "updated_at": "2026-10-05T01:00:00+00:00"}


@pytest.fixture(autouse=True)
def fake_case_access(request, monkeypatch):
    """
    M2 的每個測試都用假案件清單判斷權限；自己用到 use_test_database 的測試（接真的案件權限）不換。
    會碰到照片資料的測試，另外接上測試資料庫並放入假案件。
    """
    if "use_test_database" in request.fixturenames:
        return
    monkeypatch.setattr(access, "lookup_case", fake_lookup_case)
    module = request.module.__name__.rsplit(".", 1)[-1]
    if module in PHOTO_TEST_MODULES:
        insert_fake_cases(request.getfixturevalue("use_test_database"))
    else:
        # 不在清單裡的測試不准碰照片資料（不然會連到本機的展示資料庫，或在 CI 一片紅還看不出原因）
        def not_allowed():
            raise PhotoDataNeedsTestDatabase(f"{module} 碰到照片資料：請把它加進 conftest.py 的 PHOTO_TEST_MODULES")

        monkeypatch.setattr(evidence_db, "connection", not_allowed)


class PhotoDataNeedsTestDatabase(Exception):
    """不在 PHOTO_TEST_MODULES 的測試碰到照片資料（故意不是資料庫錯誤，頁面不會把它當成「暫時連不上」吞掉）。"""


def insert_fake_cases(url: str) -> None:
    """把 FAKE_CASES 放進測試資料庫的 cases 表；有指派技師的另外建一張工單（模擬 M5）。"""
    with db.connect(url) as conn:
        for case_id, case in FAKE_CASES.items():
            conn.execute("INSERT INTO cases (case_id, state, reporter_id, site_code) VALUES (%s, %s, %s, 'TY-PLANT-01')",
                         (case_id, case["state"], case["reporter_id"]))
            if case["assignee_id"]:
                conn.execute("INSERT INTO work_orders (work_order_id, case_id, created_by, data) VALUES (%s, %s, %s, %s)",
                             (str(uuid4()), case_id, "supervisor_a", json.dumps({"assignee_id": case["assignee_id"]})))
