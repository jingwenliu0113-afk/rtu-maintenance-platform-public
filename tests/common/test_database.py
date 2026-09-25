"""
共用資料庫的測試（docs/06 第 6 節）

- 11 張共用資料表都建得起來；再執行一次 migration 也不會出錯
- 一個案件只有一張工單，由資料庫本身擋下第二張（docs/05 第 5.3 節）
- 案件狀態只能是那 10 種；稽核紀錄只能新增，不能修改或刪除
- 展示資料（seed）可以重複放，不會重複
- 健康檢查看得到資料庫的狀態

需要資料庫在跑（docker compose up -d）。本機沒啟動時會跳過；
GitHub 的自動檢查一定會跑（設定了 REQUIRE_DATABASE，連不上就算失敗）。
測試用另一個資料庫（名稱後面加 _test，由 conftest.py 準備），不會動到你本機的展示資料。

在本機執行：
    pytest tests/common -v
"""

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.common import db

CORE_TABLES = {
    "cases", "case_inputs", "evidence", "ocr_results", "fault_analyses", "knowledge_documents",
    "citations", "work_orders", "state_transitions", "audit_logs", "model_registry",
}
CASE_ID = "22222222-2222-4222-8222-000000000001"


@pytest.fixture
def test_url(use_test_database):
    """測試資料庫的連線設定（conftest.py 準備好，每個測試開始前清空資料）。"""
    return use_test_database


@pytest.fixture
def conn(test_url):
    """每個測試一條新的連線；測試結束就把沒有 commit 的改動全部復原。"""
    with psycopg.connect(test_url) as connection:
        yield connection
        connection.rollback()


def test_migration_creates_all_core_tables(conn):
    tables = {row[0] for row in conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")}
    assert CORE_TABLES <= tables, f"缺少資料表：{sorted(CORE_TABLES - tables)}"


def test_migration_can_run_again(test_url):
    """已經執行過的 migration 不會再執行一次。"""
    assert db.migrate(test_url) == []


def test_pgvector_is_enabled(conn):
    """M4 查手冊要用的向量搜尋功能已經開啟。"""
    assert conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone()


def test_database_allows_only_one_work_order_per_case(conn):
    """一個案件只有一張工單：第二張由資料庫直接擋下（docs/06 第 6 節）。"""
    conn.execute("INSERT INTO cases (case_id, state) VALUES (%s, 'PENDING_SUPERVISOR_APPROVAL')", (CASE_ID,))
    conn.execute("INSERT INTO work_orders (work_order_id, case_id, created_by) VALUES (gen_random_uuid(), %s, 'system_agent')", (CASE_ID,))
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("INSERT INTO work_orders (work_order_id, case_id, created_by) VALUES (gen_random_uuid(), %s, 'supervisor_a')", (CASE_ID,))


def test_case_state_must_be_one_of_the_ten_states(conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO cases (case_id, state) VALUES (gen_random_uuid(), 'DONE')")


def test_audit_logs_cannot_be_changed_or_deleted(test_url):
    """稽核紀錄只能新增：修改或刪除都會被資料庫拒絕。"""
    with psycopg.connect(test_url, autocommit=True) as connection:
        connection.execute(
            "INSERT INTO audit_logs (audit_event_id, module, action, actor_id, role, event_hash) "
            "VALUES (gen_random_uuid(), 'work_order_decision', 'approve', 'supervisor_a', 'supervisor', 'hash-1')")
        with pytest.raises(psycopg.errors.RaiseException):
            connection.execute("UPDATE audit_logs SET actor_id = 'someone_else'")
        with pytest.raises(psycopg.errors.RaiseException):
            connection.execute("DELETE FROM audit_logs")


def test_seed_can_run_again_without_duplicates(test_url):
    """展示資料可以重複放；放兩次，筆數一樣。"""
    db.seed(test_url)
    with psycopg.connect(test_url) as connection:
        first = connection.execute("SELECT count(*) FROM cases").fetchone()[0]
    db.seed(test_url)
    with psycopg.connect(test_url) as connection:
        assert connection.execute("SELECT count(*) FROM cases").fetchone()[0] == first
        active = connection.execute("SELECT model_id FROM model_registry WHERE role = 'active'").fetchall()
    assert first >= 3
    assert active == [("gemma4:12b-it-q4_K_M",)], "現在使用的模型要跟 docs/11 第 8 節一致"


def test_reset_only_works_on_test_database():
    """「清空資料」只能用在測試資料庫；碰到正式的資料庫，連線之前就直接拒絕。"""
    with pytest.raises(RuntimeError):
        db.reset_test_data("postgresql://rtu:not-used@127.0.0.1:5432/rtu_platform")


def test_health_reports_database_ok(test_url):
    from app.main import app  # 只有這個測試需要主程式

    response = TestClient(app).get("/api/v1/health")
    assert response.json()["data"]["database"] == "ok"
