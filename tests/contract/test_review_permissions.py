"""
M3 人工覆核只限主管｜契約測試（docs/03 第 4.3 節、docs/06 第 3 節）

- 覆核一定要登入：沒登入回 401
- 只有主管可以覆核：技師、報修者、稽核都回 403
- 覆核者看登入的帳號：請求裡的 actor_id 跟登入的人不一樣就擋下，不能冒用別人；有回傳 actor_id 的話，一定是登入的帳號
- 被擋下時一律回共同錯誤格式 ErrorEnvelope

這支測試是組長的；M3 換成真實版本以後也要通過（先建立一筆分析，再用它的 fault_analysis_id 覆核）。
需要資料庫在跑（docker compose up -d）；用的是 _test 資料庫。
    pytest tests/contract/test_review_permissions.py -q
"""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.common import db
from app.common.schemas import ErrorEnvelope, SuccessEnvelope
from app.main import app


def login(account_id=None):
    """開一個瀏覽器；有給帳號就先登入那個 Demo 帳號。"""
    browser = TestClient(app)
    if account_id:
        assert browser.post("/api/v1/demo/session", json={"account_id": account_id}).status_code == 200
    return browser


def stuck_damper_window():
    """風門卡在全開的 2 小時感測資料（每分鐘一筆，docs/03 第 4.2 節的欄位）。"""
    start = datetime(2021, 4, 6, 12, 0, tzinfo=timezone(timedelta(hours=-4)))
    observations = [{"timestamp": (start + timedelta(minutes=i)).isoformat(), "outdoor_air_temp_c": 22.0 + 0.01 * i,
                     "return_air_temp_c": 20.3, "mixed_air_temp_c": 21.9 + 0.01 * i,
                     "supply_air_temp_c": 12.4 + 0.1 * (i % 3), "oa_damper_command_pct": 100.0,
                     "fan_status": 1, "cooling_call": 1, "economizer_enabled": 1} for i in range(120)]
    return {"telemetry_dataset_id": "lbnl-rtu-experimental-v1", "telemetry_window_id": "review-permission-test",
            "observations": observations, "source_evidence_ids": []}


@pytest.fixture
def fault_analysis_id(use_test_database):
    """主管先在一個案件上做一次故障分析，回傳它的 fault_analysis_id。"""
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state) VALUES (%s, 'PENDING_ANALYSIS')", (case_id,))
    response = login("supervisor_a").post(f"/api/v1/cases/{case_id}/fault-analyses", json=stuck_damper_window(),
                                          headers={"Idempotency-Key": str(uuid4())})
    assert response.status_code == 201, response.text
    return SuccessEnvelope.model_validate(response.json()).data["fault_analysis_id"]


def review(browser, fault_analysis_id, actor_id):
    return browser.post(f"/api/v1/fault-analyses/{fault_analysis_id}/reviews",
                        json={"review_label": "oa_damper_stuck", "review_note": "現場確認風門卡在全開",
                              "actor_id": actor_id},
                        headers={"Idempotency-Key": str(uuid4())})


def test_supervisor_can_review_as_themselves(fault_analysis_id):
    """主管用自己的帳號覆核：成功；回傳的覆核者是登入的帳號。"""
    response = review(login("supervisor_a"), fault_analysis_id, "supervisor_a")
    assert response.status_code == 200, response.text
    assert SuccessEnvelope.model_validate(response.json()).data.get("actor_id", "supervisor_a") == "supervisor_a"


def test_review_without_login_returns_401(fault_analysis_id):
    """沒登入就覆核：回 401，要先登入。"""
    response = review(login(), fault_analysis_id, "supervisor_a")
    assert response.status_code == 401, response.text
    assert ErrorEnvelope.model_validate(response.json()).error.code == "UNAUTHORIZED"


@pytest.mark.parametrize("account_id", ["technician_a", "reporter_a", "auditor"])
def test_only_supervisors_can_review(fault_analysis_id, account_id):
    """不是主管（技師、報修者、稽核）就算填自己的帳號，也回 403。"""
    response = review(login(account_id), fault_analysis_id, account_id)
    assert response.status_code == 403, response.text
    ErrorEnvelope.model_validate(response.json())


def test_cannot_review_as_someone_else(fault_analysis_id):
    """主管 A 登入，卻在請求裡填主管 B：擋下，不能冒用別人的身分。"""
    response = review(login("supervisor_a"), fault_analysis_id, "supervisor_b")
    assert response.status_code in (400, 403), response.text
    ErrorEnvelope.model_validate(response.json())
