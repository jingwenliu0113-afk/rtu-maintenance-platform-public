"""
M1 測試共用的設定。

要用資料庫的測試用 m1_db：根目錄 conftest.py 的 use_test_database（_test 資料庫，每個測試前清空），
再放好名冊（sites、assets 也會被清空，所以每個測試自己放；內容跟 db/seed.sql 一樣）。
本機沒有啟動資料庫時，這些測試會跳過；GitHub 自動檢查一定會跑。
"""

import pytest

from app.common import db
from app.modules.intake.roster import ASSETS, SITES


@pytest.fixture
def m1_db(use_test_database):
    with db.connect() as conn:
        for site_code, site_name in SITES.items():
            conn.execute("INSERT INTO sites (site_code, site_name) VALUES (%s, %s)", (site_code, site_name))
            for asset_id in sorted(ASSETS[site_code]):
                conn.execute("INSERT INTO assets (site_code, asset_id) VALUES (%s, %s)", (site_code, asset_id))
    return use_test_database
