"""
M2 測試共用的設定（pytest 會自動讀這個檔案）。

案件權限（access.lookup_case）平常要問資料庫（共用的 cases.get_case_view）。
大部分 M2 測試只想測「M2 自己的規則」，不想每台電腦都要開資料庫，所以這裡換成一份固定的假案件清單，
判斷規則照 cases.get_case_view 的寫法：

    主管、稽核：全部案件；報修者：自己報修的案件；技師：工單指派給自己的案件；
    看不到 → 404 CASE_NOT_FOUND（跟不存在一樣）；Demo 管理 → 403。

真的接資料庫的測試在 test_access_database.py（用 use_test_database，沒開資料庫時跳過，GitHub 自動檢查會跑）。
"""

import pytest

from app.common.errors import ApiError
from app.modules.evidence_ocr import access, evidence_db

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
    M2 的每個測試都用假案件清單，也不寫資料庫（假案件不在資料庫裡）；
    用到 use_test_database 的測試（接真的資料庫）兩個都不換。寫資料庫的測試在 test_database_writes.py。
    """
    if "use_test_database" in request.fixturenames:
        return
    monkeypatch.setattr(access, "lookup_case", fake_lookup_case)
    for name in ("record_upload", "record_ocr", "record_review"):
        monkeypatch.setattr(evidence_db, name, lambda *_args: None)
