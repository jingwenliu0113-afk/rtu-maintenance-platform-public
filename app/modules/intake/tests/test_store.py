"""
M1 第 8 步：案件、草稿存進共用資料庫（store.py、007_m1_intake.sql）。

要用資料庫：本機先 docker compose up -d；沒啟動會跳過，GitHub 自動檢查一定會跑。
    pytest app/modules/intake/tests/test_store.py -q
"""

from app.common import db


def test_m1_tables_exist(m1_db):
    with db.connect() as conn:
        names = {row[0] for row in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    assert {"intake_drafts", "intake_line_users"} <= names


# ---------- 名冊改讀共用的 sites、assets（tasks/M1 第 8 步第 1 點） ----------

def test_roster_is_read_from_the_shared_tables(m1_db):
    from app.modules.intake import roster

    assert roster.from_database() == roster.SEED


def test_a_site_removed_from_the_shared_tables_is_rejected(m1_db):
    from app.modules.intake import roster

    with db.connect() as conn:
        conn.execute("DELETE FROM assets WHERE site_code = 'TC-WH-01'")
        conn.execute("DELETE FROM sites WHERE site_code = 'TC-WH-01'")
    current = roster.from_database()
    assert not current.is_valid_site("TC-WH-01")
    assert current.is_valid_site("TY-PLANT-01")
    assert not current.is_valid_asset("RTU-11", "TY-PLANT-01")
    assert current.is_valid_asset("RTU-10", "TY-PLANT-01")
