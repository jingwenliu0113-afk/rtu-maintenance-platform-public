"""
M1 第 8 步：案件、草稿存進共用資料庫（store.py、007_m1_intake.sql）。

要用資料庫：本機先 docker compose up -d；沒啟動會跳過，GitHub 自動檢查一定會跑。
    pytest app/modules/intake/tests/test_store.py -q
"""

from datetime import datetime, timezone
from uuid import uuid4

from app.common import audit, db
from app.common.auth import DEMO_ACCOUNTS, SYSTEM_AGENT
from app.modules.intake import roster
from app.modules.intake.store import store

REPORTER = DEMO_ACCOUNTS["reporter_a"]


def test_m1_tables_exist(m1_db):
    with db.connect() as conn:
        names = {row[0] for row in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    assert {"intake_drafts", "intake_line_users"} <= names


# ---------- 名冊改讀共用的 sites、assets（tasks/M1 第 8 步第 1 點） ----------

def test_roster_is_read_from_the_shared_tables(m1_db):
    assert roster.from_database() == roster.SEED


def test_a_site_removed_from_the_shared_tables_is_rejected(m1_db):
    with db.connect() as conn:
        conn.execute("DELETE FROM assets WHERE site_code = 'TC-WH-01'")
        conn.execute("DELETE FROM sites WHERE site_code = 'TC-WH-01'")
    current = roster.from_database()
    assert not current.is_valid_site("TC-WH-01")
    assert current.is_valid_site("TY-PLANT-01")
    assert not current.is_valid_asset("RTU-11", "TY-PLANT-01")
    assert current.is_valid_asset("RTU-10", "TY-PLANT-01")


# ---------- 案件、草稿存進共用資料庫（tasks/M1 第 8 步第 1 點） ----------


def test_created_case_is_in_the_shared_cases_table(m1_db):
    record = store.create(REPORTER.actor_id, actor=REPORTER, request_id=str(uuid4()))
    with db.connect() as conn:
        row = conn.execute("SELECT state, reporter_id, case_code FROM cases WHERE case_id = %s",
                           (record.case_id,)).fetchone()
    assert row == ("INTAKE_DRAFT", "reporter_a", record.case_code)
    assert [event["action"] for event in audit.list_for_case(record.case_id)] == ["create_case"]


def test_same_idempotency_key_returns_the_first_case(m1_db):
    first = store.create(REPORTER.actor_id, "key-1", actor=REPORTER, request_id=str(uuid4()))
    again = store.create(REPORTER.actor_id, "key-1", actor=REPORTER, request_id=str(uuid4()))
    assert again.case_id == first.case_id
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM cases").fetchone() == (1,)


def test_draft_is_saved_and_read_back(m1_db):
    record = store.create(REPORTER.actor_id, actor=REPORTER, request_id=str(uuid4()))
    with db.connect() as conn, conn.transaction():
        locked = store.lock(conn, record.case_id)
        locked.draft.apply_message("m1", "桃園一廠 RTU-03 不冷", datetime(2026, 10, 7, 9, tzinfo=timezone.utc))
        store.save_draft(conn, locked)
    assert store.get(record.case_id).draft.output_fields()["asset_id"] == "RTU-03"


def test_line_case_remembers_the_line_user_but_never_shows_it(m1_db):
    record = store.create(None, actor=SYSTEM_AGENT, request_id="evt-1", line_user_id="U-test-1",
                          channel="line_simulator")
    again = store.get_by_code(record.case_code.lower())
    assert again.case_id == record.case_id and again.line_user_id == "U-test-1"
    assert "U-test-1" not in repr(again)
    with db.connect() as conn:
        logged = conn.execute("SELECT count(*) FROM audit_logs WHERE data::text LIKE '%U-test-1%'").fetchone()
    assert logged == (0,), "LINE 使用者 ID 不能寫進稽核紀錄（docs/01 第 5.5 節）"


def test_line_case_is_claimed_by_the_first_reporter_only(m1_db):
    record = store.create(None, actor=SYSTEM_AGENT, request_id="evt-2", line_user_id="U-test-2",
                          channel="line_simulator")
    assert store.claim(record, REPORTER, str(uuid4())) is True
    assert store.claim(store.get(record.case_id), DEMO_ACCOUNTS["reporter_b"], str(uuid4())) is False
    assert store.get(record.case_id).reporter_id == "reporter_a"
    assert [event["action"] for event in audit.list_for_case(record.case_id)] == ["create_case", "claim_case"]


def test_cases_not_made_by_m1_are_invisible(m1_db):
    """M5、M3 測試直接建的案件沒有 M1 草稿：M1 找不到（不會當成自己的案件處理）。"""
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state) VALUES (%s, 'PENDING_ANALYSIS')", (case_id,))
    assert store.get(case_id) is None


def test_recent_lists_newest_first_and_only_the_reporters_own(m1_db):
    first = store.create(REPORTER.actor_id, actor=REPORTER, request_id=str(uuid4()))
    second = store.create(REPORTER.actor_id, actor=REPORTER, request_id=str(uuid4()))
    other = DEMO_ACCOUNTS["reporter_b"]
    store.create(other.actor_id, actor=other, request_id=str(uuid4()))
    assert [r.case_id for r in store.recent("reporter_a")] == [second.case_id, first.case_id]
    assert len(store.recent()) == 3
