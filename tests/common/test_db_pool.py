"""
資料庫連線池｜測試（11/8 組長決定把 Rust 實驗驗過的連線池併進專題）

app/common/db.py 的 connect() 沒指定網址時，從連線池借一條連線，用完還回去，不用每個請求都重新連資料庫。
併進來之前先修好的三個問題，各有測試：
1. 沒裝 psycopg_pool（組員還沒重裝套件）就照原本的方式每次開新連線，系統照樣能用
2. 資料庫連不上時不能卡 30 秒：借不到連線幾秒內就改用原本的方式（連不上就馬上報錯）
3. 資料庫重開後池子裡的舊連線會壞：借出前先檢查，壞的換一條新的

前面的測試不需要資料庫；最後幾個要資料庫，沒啟動時會跳過。
    pytest tests/common/test_db_pool.py -q
"""

import threading

import psycopg
import pytest

from app.common import db


class FakeConnection:
    """假的連線：記錄是誰開的，用 with 包起來時跟真的一樣。"""

    def __init__(self, source):
        self.source = source

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakePool:
    """假的連線池：記錄建立幾次、用什麼設定建立。"""

    created = []
    fail_open = False
    fail_lend = False

    def __init__(self, conninfo, **settings):
        self.conninfo = conninfo
        self.settings = settings
        self.closed = False
        FakePool.created.append(self)

    def open(self, wait=False, timeout=30.0):
        self.open_wait = wait
        self.open_timeout = timeout
        if FakePool.fail_open:
            raise db.PoolTimeout("資料庫連不上")

    def connection(self, timeout=None):
        self.lend_timeout = timeout
        if FakePool.fail_lend:
            raise db.PoolTimeout("借不到連線")
        return FakeConnection("pool")

    def close(self, timeout=5.0):
        self.closed = True

    @staticmethod
    def check_connection(conn):
        pass


@pytest.fixture
def fake_pool(monkeypatch):
    """把連線池換成假的、把「開新連線」也換成假的，不用真的資料庫。"""
    pytest.importorskip("psycopg_pool")
    FakePool.created = []
    FakePool.fail_open = False
    FakePool.fail_lend = False
    monkeypatch.setattr(db, "ConnectionPool", FakePool, raising=False)
    monkeypatch.setattr(db.psycopg, "connect", lambda url, **kw: FakeConnection("direct"))
    monkeypatch.setenv("DATABASE_URL", "postgresql://example/fake_db")
    monkeypatch.delenv("RTU_DB_POOL", raising=False)
    monkeypatch.setattr(db, "_pools", {}, raising=False)
    monkeypatch.setattr(db, "_pool_failed_at", {}, raising=False)
    return FakePool


def test_connect_borrows_from_the_pool(fake_pool):
    with db.connect() as conn:
        assert conn.source == "pool"
    assert len(fake_pool.created) == 1
    pool = fake_pool.created[0]
    assert pool.conninfo == "postgresql://example/fake_db"
    assert pool.settings["max_size"] == db.POOL_MAX_SIZE == 16
    assert pool.settings["check"] is fake_pool.check_connection      # 借出前先檢查連線（問題 3）
    assert pool.settings["kwargs"] == {"prepare_threshold": None}    # 不在共用連線上留預備語句，行為跟每次新連線一樣
    assert pool.lend_timeout == db.POOL_WAIT_SECONDS <= 3             # 借不到不能等 30 秒（問題 2）


def test_the_same_pool_is_reused(fake_pool):
    for _ in range(3):
        with db.connect():
            pass
    assert len(fake_pool.created) == 1


def test_only_one_pool_even_when_many_requests_start_together(fake_pool):
    threads = [threading.Thread(target=lambda: db.connect().__enter__()) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(fake_pool.created) == 1


def test_explicit_url_still_opens_a_new_connection(fake_pool):
    """指定網址（測試、建資料庫、migration 工具）照原本每次開新連線，不進連線池。"""
    with db.connect("postgresql://example/other_db") as conn:
        assert conn.source == "direct"
    assert fake_pool.created == []


def test_without_the_package_it_works_like_before(fake_pool, monkeypatch):
    """組員還沒重新安裝套件（沒有 psycopg_pool）：照原本的方式連，系統照樣能用（問題 1）。"""
    monkeypatch.setattr(db, "ConnectionPool", None)
    with db.connect() as conn:
        assert conn.source == "direct"


def test_pool_can_be_turned_off(fake_pool, monkeypatch):
    """遇到奇怪的資料庫問題時，設 RTU_DB_POOL=0 就改回每次開新連線，不用改程式。"""
    monkeypatch.setenv("RTU_DB_POOL", "0")
    with db.connect() as conn:
        assert conn.source == "direct"
    assert fake_pool.created == []


def test_falls_back_quickly_when_the_pool_cannot_lend(fake_pool):
    """池子借不到連線（資料庫連不上、或同時太多人）：改用原本的方式開一條，不卡住（問題 2）。"""
    fake_pool.fail_lend = True
    with db.connect() as conn:
        assert conn.source == "direct"


def test_database_down_does_not_wait_for_the_pool_every_time(fake_pool):
    """池子開不起來（資料庫連不上）：這次改用原本的方式；之後一小段時間內不再等池子，連不上就馬上報錯。"""
    fake_pool.fail_open = True
    for _ in range(3):
        with db.connect() as conn:
            assert conn.source == "direct"
    assert len(fake_pool.created) == 1
    assert fake_pool.created[0].closed
    assert fake_pool.created[0].open_timeout == db.POOL_WAIT_SECONDS


def test_pools_are_closed_when_the_program_ends(fake_pool):
    with db.connect():
        pass
    db.close_pools()
    assert fake_pool.created[0].closed
    assert db._pools == {}


def test_a_forked_child_does_not_reuse_the_parents_pool(fake_pool):
    """複製出來的子程序不能共用父程序的連線（也不能把它關掉，會連父程序的一起斷）。"""
    with db.connect():
        pass
    db._forget_pools_after_fork()
    assert db._pools == {}
    assert not fake_pool.created[0].closed


# ---- 下面要資料庫 ----

@pytest.fixture
def real_pool(use_test_database, monkeypatch):
    """
    真的連線池，連測試資料庫。先關掉別的測試留下的池子（裡面可能已經有好幾條連線），從乾淨的開始。
    不把網址交給測試函式：測試失敗時 pytest 會印出參數，網址裡有密碼。要網址就用 db.database_url()。
    """
    pytest.importorskip("psycopg_pool")
    monkeypatch.delenv("RTU_DB_POOL", raising=False)
    db.close_pools()
    yield
    db.close_pools()


def test_connections_are_reused(real_pool):
    """同一個程序連續兩次 connect()，用的是同一條資料庫連線（沒有每次重新連）。"""
    with db.connect() as conn:
        first = conn.info.backend_pid
    with db.connect() as conn:
        second = conn.info.backend_pid
    assert first == second


def test_commit_and_rollback_work_like_before(real_pool):
    """用 with 包起來：成功就 commit；出錯就整個復原。跟原本每次開新連線一樣。"""
    url = db.database_url()
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute("CREATE TABLE IF NOT EXISTS pool_probe (n integer)")
        admin.execute("TRUNCATE pool_probe")
    try:
        with db.connect() as conn:
            conn.execute("INSERT INTO pool_probe VALUES (1)")
        with pytest.raises(RuntimeError):
            with db.connect() as conn:
                conn.execute("INSERT INTO pool_probe VALUES (2)")
                raise RuntimeError("中途出錯")
        with psycopg.connect(url) as check:
            assert [row[0] for row in check.execute("SELECT n FROM pool_probe ORDER BY n")] == [1]
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute("DROP TABLE pool_probe")


def test_a_broken_pooled_connection_is_replaced(real_pool):
    """資料庫那邊把連線斷掉（例如資料庫重開）：下一次 connect() 換一條新的，不會出錯（問題 3）。"""
    with db.connect() as conn:
        pid = conn.info.backend_pid
    with psycopg.connect(db.database_url(), autocommit=True) as admin:
        assert admin.execute("SELECT pg_terminate_backend(%s)", (pid,)).fetchone()[0]
    with db.connect() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1
        assert conn.info.backend_pid != pid
