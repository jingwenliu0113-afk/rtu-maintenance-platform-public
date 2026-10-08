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
