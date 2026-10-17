"""
測試共用的設定（pytest 會自動讀這個檔案）

要用資料庫的測試，一律用測試專用的資料庫（名稱是原本的加上 _test），不會動到你本機的展示資料。
本機沒有啟動資料庫時，這些測試會跳過；GitHub 的自動檢查設定了 REQUIRE_DATABASE，連不上就算失敗。
"""

import os

import pytest

from app.common import db


@pytest.fixture(autouse=True)
def ocr_engine_for_tests(monkeypatch):
    """
    M2 的預設讀字引擎是 Paddle（組長 2026-10-17 定案），但一般測試環境（requirements.txt、GitHub 自動檢查）沒有裝 Paddle：
    測試一律先明確設 RTU_OCR_ENGINE=tesseract，結果才穩定。要測預設值或 Paddle 的測試自己 delenv／setenv。
    """
    monkeypatch.setenv("RTU_OCR_ENGINE", "tesseract")


@pytest.fixture(scope="session")
def test_database_url():
    """準備一個全新的測試資料庫，並執行全部 migration。整個測試過程只準備一次。"""
    if db.status() != "ok":
        if os.environ.get("REQUIRE_DATABASE"):
            pytest.fail("自動檢查需要資料庫，但是連不上")
        pytest.skip("資料庫沒有啟動（先執行 docker compose up -d），跳過要用資料庫的測試")
    url = db.create_test_database()
    db.migrate(url)
    return url


@pytest.fixture
def use_test_database(test_database_url, monkeypatch):
    """這個測試裡，所有程式連資料庫都改連測試資料庫；測試開始前先把裡面的資料清空。"""
    monkeypatch.setenv("DATABASE_URL", test_database_url)
    db.reset_test_data(test_database_url)
    return test_database_url
