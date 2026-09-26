"""
共用稽核紀錄｜測試（app/common/audit.py；docs/06 第 3 節、docs/05 第 5.6 節）

- 每一筆都有契約要的欄位：actor、role、action、before、after、timestamp、request／correlation ID、
  證據／模型／索引版本、有沒有用備援
- 同一個案件的紀錄串成一條雜湊鏈；五個模組寫進同一條鏈，偷改任何一筆都會被發現
- 不同案件各自一條鏈

需要資料庫在跑（docker compose up -d）；用的是 _test 資料庫。
    pytest tests/common/test_audit.py -q
"""

from uuid import uuid4

import pytest

from app.common import audit, db
from app.common.auth import DEMO_ACCOUNTS

SUPERVISOR = DEMO_ACCOUNTS["supervisor_a"]
REPORTER = DEMO_ACCOUNTS["reporter_a"]


@pytest.fixture(autouse=True)
def clean_start(use_test_database):
    """每個測試都從空的測試資料庫開始。"""


def new_case(state="INTAKE_DRAFT"):
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state) VALUES (%s, %s)", (case_id, state))
    return case_id


def write(case_id, module, action, actor, **extra):
    """在一個交易裡鎖住案件、寫一筆稽核紀錄（跟模組的寫法一樣）。"""
    with db.connect() as conn, conn.transaction():
        conn.execute("SELECT 1 FROM cases WHERE case_id = %s FOR UPDATE", (case_id,))
        snapshot = {"case_state": "INTAKE_DRAFT"}
        event = audit.new_event(case_id, action, actor, snapshot, snapshot, str(uuid4()), **extra)
        return audit.append(conn, module, event)


def test_events_have_the_contract_fields():
    """每一筆都有契約要的欄位；模組可以另外加自己的欄位。"""
    event = write(new_case(), "intake", "update_intake", REPORTER, changed_fields=["site_code"])
    required = {
        "audit_event_id", "case_id", "action", "actor_id", "role", "before", "after", "timestamp",
        "request_id", "correlation_id", "evidence_versions", "model_version", "index_version",
        "fallback_used", "previous_hash", "event_hash",
    }
    assert required <= event.keys()
    assert (event["actor_id"], event["role"], event["changed_fields"]) == ("reporter_a", "reporter", ["site_code"])
    assert event["correlation_id"] == event["request_id"]
    assert (event["evidence_versions"], event["model_version"], event["fallback_used"]) == ([], None, False)


def test_modules_share_one_chain_per_case():
    """兩個模組寫同一個案件：串成同一條鏈，每一筆接在上一筆後面；存進資料庫的也一樣。"""
    case_id = new_case()
    first = write(case_id, "intake", "update_intake", REPORTER)
    second = write(case_id, "work_order_decision", "create_draft", SUPERVISOR, model_version="rule-baseline-v1")
    third = write(case_id, "common", "security_rejection", REPORTER, attempted_action="read_case")
    assert first["previous_hash"] is None
    assert second["previous_hash"] == first["event_hash"]
    assert third["previous_hash"] == second["event_hash"]

    stored = audit.list_for_case(case_id)
    assert [event["audit_event_id"] for event in stored] == [e["audit_event_id"] for e in (first, second, third)]
    assert audit.verify_chain(stored)
    with db.connect() as conn:
        modules = [row[0] for row in conn.execute(
            "SELECT module FROM audit_logs WHERE case_id = %s ORDER BY sequence_no", (case_id,))]
    assert modules == ["intake", "work_order_decision", "common"]


def test_tampering_is_detected():
    """偷改任何一筆的內容、或是抽掉中間一筆，都檢查得出來。"""
    case_id = new_case()
    for action in ("update_intake", "submit_intake", "create_draft"):
        write(case_id, "intake", action, REPORTER)
    events = audit.list_for_case(case_id)
    assert audit.verify_chain(events)

    changed = [dict(event) for event in events]
    changed[1]["actor_id"] = "reporter_b"
    assert not audit.verify_chain(changed)
    assert not audit.verify_chain([events[0], events[2]])


def test_each_case_has_its_own_chain():
    """不同案件各自一條鏈：另一個案件的第一筆，前一筆雜湊值是空的。"""
    write(new_case(), "intake", "update_intake", REPORTER)
    other = write(new_case(), "intake", "update_intake", REPORTER)
    assert other["previous_hash"] is None
