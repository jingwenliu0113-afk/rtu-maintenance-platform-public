"""
共用資料庫（PostgreSQL，依 06_共同整合契約 第 6 節）

連線網址放在 .env 的 DATABASE_URL（範本見 .env.example；.env 不上傳 GitHub）。常用指令：

    docker compose up -d              啟動資料庫
    python -m app.common.db migrate   建立／更新資料表（照 db/migrations 的編號順序，做過的不會再做）
    python -m app.common.db seed      放入展示用的資料（可以重複執行）

資料表只能用 migration 修改：新增一個編號更大的 .sql 檔，不要改已經執行過的檔案。

連線池（2026-11-08 組長決定併入；依據 Rust 實驗的實測：每個請求重新連資料庫，連線就佔大部分時間、壓力一大就出錯）：
connect() 沒指定網址時，從連線池借一條已經開好的連線，用完還回去。用法不變，一樣用 with 包起來。
- 沒裝 psycopg_pool、或 .env 設 RTU_DB_POOL=0：照原本的方式每次開新連線。
- 借不到連線（資料庫連不上、或同時太多人）：幾秒內改用原本的方式；資料庫真的連不上，就跟原本一樣報錯。
- 借出前先檢查連線還通不通（資料庫重開過，舊連線會壞），壞的換一條新的。
"""

import atexit
import os
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

try:
    from psycopg_pool import ConnectionPool, PoolTimeout
except ImportError:   # 組員還沒重新執行 pip install -r requirements.txt：照原本的方式連，系統照樣能用
    ConnectionPool = None

    class PoolTimeout(psycopg.OperationalError):
        """沒裝 psycopg_pool 時的替身（不會被丟出來）。"""

POOL_MAX_SIZE = 16          # 最多同時開幾條（跟 Rust 實驗一樣）
POOL_WAIT_SECONDS = 2       # 借不到連線最多等幾秒，就改用原本的方式（原本套件預設等 30 秒）
POOL_RETRY_SECONDS = 10     # 池子開不起來（資料庫連不上）之後，這段時間內不再等池子，直接用原本的方式

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = ROOT / "db" / "migrations"
SEED_FILE = ROOT / "db" / "seed.sql"


def _load_env_file() -> None:
    """讀 .env 裡的設定。已經設定的環境變數優先，不會被覆蓋（GitHub 自動檢查用的就是環境變數）。"""
    env_file = ROOT / ".env"
    if not env_file.is_file():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


_load_env_file()


def database_url() -> str | None:
    return os.environ.get("DATABASE_URL") or None


def status() -> str:
    """給健康檢查用：not_configured（沒設定）、ok（連得上）、unavailable（連不上）。"""
    url = database_url()
    if not url:
        return "not_configured"
    try:
        with psycopg.connect(url, connect_timeout=2) as conn:
            conn.execute("SELECT 1")
        return "ok"
    except psycopg.Error:
        return "unavailable"


def connect(url: str | None = None):
    """
    拿一條資料庫連線。用 with 包起來，離開時自動 commit；出錯就整個復原。
    沒指定網址（平常的程式）：從連線池借，離開 with 時還回去。
    指定網址（測試、建資料庫、migration 工具）：照原本每次開一條新的，離開 with 時關掉。
    """
    if url:
        return psycopg.connect(url)
    url = database_url()
    if not url:
        raise RuntimeError("還沒設定 DATABASE_URL：請先把 .env.example 複製成 .env")
    if ConnectionPool is None or os.environ.get("RTU_DB_POOL", "1").strip() == "0":
        return psycopg.connect(url)
    return _borrow(url)


_pools: dict = {}             # 網址 → 連線池（每個程序各自一份）
_pool_failed_at: dict = {}    # 網址 → 上次池子開不起來的時間
_pools_lock = threading.Lock()


def _pool_for(url: str):
    """這個網址的連線池；資料庫連不上、池子開不起來就回傳 None（這次改用原本的方式）。"""
    with _pools_lock:
        pool = _pools.get(url)
        if pool is not None:
            return pool
        failed_at = _pool_failed_at.get(url)
        if failed_at is not None and time.monotonic() - failed_at < POOL_RETRY_SECONDS:
            return None
        pool = ConnectionPool(url, min_size=1, max_size=POOL_MAX_SIZE, open=False, name="rtu-db",
                              check=ConnectionPool.check_connection,   # 借出前先檢查，壞的換新的
                              kwargs={"prepare_threshold": None})      # 不在共用的連線上留預備語句，行為跟每次新連線一樣
        try:
            pool.open(wait=True, timeout=POOL_WAIT_SECONDS)
        except PoolTimeout:
            pool.close()
            _pool_failed_at[url] = time.monotonic()
            return None
        _pool_failed_at.pop(url, None)
        _pools[url] = pool
        return pool


@contextmanager
def _borrow(url: str):
    """從連線池借一條；借不到（資料庫連不上、或同時太多人）就改用原本的方式開一條新的。"""
    with ExitStack() as stack:
        pool = _pool_for(url)
        conn = None
        if pool is not None:
            try:
                conn = stack.enter_context(pool.connection(timeout=POOL_WAIT_SECONDS))
            except PoolTimeout:
                conn = None
        if conn is None:
            conn = stack.enter_context(psycopg.connect(url))
        yield conn


def close_pools() -> None:
    """程式結束時關掉所有連線池。"""
    with _pools_lock:
        pools = list(_pools.values())
        _pools.clear()
    for pool in pools:
        pool.close(timeout=1)


def _forget_pools_after_fork() -> None:
    """複製出來的子程序：不沿用父程序的連線（也不關掉，關了會連父程序的一起斷），需要時自己開新的池子。"""
    global _pools_lock
    _pools.clear()
    _pool_failed_at.clear()
    _pools_lock = threading.Lock()


atexit.register(close_pools)
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_pools_after_fork)


def migrate(url: str | None = None) -> list[str]:
    """照編號順序執行還沒做過的 migration，回傳這次做了哪些。每一個檔案在同一個交易裡，失敗就整個復原。"""
    done = []
    with connect(url) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations ("
                     "filename TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
        applied = {row[0] for row in conn.execute("SELECT filename FROM schema_migrations")}
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.name in applied:
                continue
            with conn.transaction():
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (filename) VALUES (%s)", (path.name,))
            done.append(path.name)
    return done


def pending_migrations(url: str | None = None) -> list[str]:
    """還沒執行的 migration（檔名）；資料表都是最新的就回傳空的。"""
    with connect(url) as conn:
        exists = conn.execute("SELECT to_regclass('schema_migrations')").fetchone()[0]
        applied = {row[0] for row in conn.execute("SELECT filename FROM schema_migrations")} if exists else set()
    return [path.name for path in sorted(MIGRATIONS_DIR.glob("*.sql")) if path.name not in applied]


def seed(url: str | None = None) -> None:
    """放入展示用的資料（db/seed.sql）。已經存在的會跳過，可以重複執行。"""
    with connect(url) as conn:
        conn.execute(SEED_FILE.read_text(encoding="utf-8"))


def create_test_database() -> str:
    """
    準備測試用的資料庫（名稱是原本的加上 _test），把裡面清空，回傳它的連線設定。
    測試只動這個資料庫，不會動到你本機的展示資料。
    """
    url = database_url()
    test_name = f"{conninfo_to_dict(url)['dbname']}_test"
    with psycopg.connect(url, autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (test_name,)).fetchone():
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(test_name)))
    test_url = make_conninfo(url, dbname=test_name)
    with psycopg.connect(test_url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    return test_url


def reset_test_data(url: str) -> None:
    """
    清空測試資料庫裡的全部資料（資料表留著）。每個測試開始前用，讓測試互不影響。
    只准用在名稱是 _test 結尾的資料庫；碰到正式的資料庫，連線之前就拒絕。
    """
    if not conninfo_to_dict(url).get("dbname", "").endswith("_test"):
        raise RuntimeError("只能清空測試資料庫（資料庫名稱要是 _test 結尾）")
    with psycopg.connect(url) as conn:
        tables = [row[0] for row in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'schema_migrations'")]
        # 稽核紀錄平常不准清空；只有在測試資料庫裡，暫時關掉保護再清
        conn.execute("ALTER TABLE audit_logs DISABLE TRIGGER USER")
        conn.execute(sql.SQL("TRUNCATE {} CASCADE").format(sql.SQL(", ").join(map(sql.Identifier, tables))))
        conn.execute("ALTER TABLE audit_logs ENABLE TRIGGER USER")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "migrate":
        names = migrate()
        print("執行了：" + "、".join(names) if names else "資料表已經是最新的，沒有要執行的 migration")
    elif command == "seed":
        seed()
        print("展示資料已放入（已經存在的會跳過）")
    else:
        print("用法：python -m app.common.db migrate 或 python -m app.common.db seed")
        sys.exit(2)
