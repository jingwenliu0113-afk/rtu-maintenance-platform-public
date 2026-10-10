"""
M3 測試共用工具。

- 不需要資料庫的測試（品質檢查、特徵、模型、pipeline）直接跑。
- API 與頁面的測試要用資料庫：跟 M5 一樣用根目錄 conftest.py 的 use_test_database（_test 資料庫，
  不會動到展示資料）；本機沒有啟動資料庫時會跳過，GitHub 自動檢查一定會跑。
- 用一個只掛 M3 的小 app 測 API：其他模組壞了也不影響；「誰在操作」用 dependency_overrides 指定。
"""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common import db
from app.common.auth import DEMO_ACCOUNTS, current_actor, install_demo_login
from app.common.errors import register_error_handlers
from app.modules.fault_analysis.model import MODEL_PATH, clear_cache
from app.modules.fault_analysis.router import router

EASTERN = timezone(timedelta(hours=-4))

needs_model = pytest.mark.skipif(not MODEL_PATH.exists(), reason="沒有模型檔：凍結的 artifacts/rf_model.pkl 在 repo 裡（git pull 取得）；不要為了測試重新訓練，訓練會覆蓋凍結的模型檔")

m3_app = FastAPI()
register_error_handlers(m3_app)
install_demo_login(m3_app)
m3_app.include_router(router)


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    monkeypatch.delenv("M3_MODEL_PATH", raising=False)
    monkeypatch.delenv("M3_RULES_PATH", raising=False)
    clear_cache()
    yield
    clear_cache()
    m3_app.dependency_overrides.clear()


@pytest.fixture
def client(use_test_database) -> TestClient:
    """只掛 M3 的 app；預設以主管 A 操作（要換人用 login(...)）。"""
    login("supervisor_a")
    return TestClient(m3_app)


def login(account_id: str) -> None:
    actor = DEMO_ACCOUNTS[account_id]
    m3_app.dependency_overrides[current_actor] = lambda: actor


def logout() -> None:
    m3_app.dependency_overrides.pop(current_actor, None)


def new_case(state: str = "PENDING_ANALYSIS") -> str:
    """在測試資料庫建一個案件（模擬 M1 已經把案件送來分析）。"""
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state) VALUES (%s, %s)", (case_id, state))
    return case_id


@pytest.fixture
def case_id(use_test_database) -> str:
    return new_case()


def make_window(rows: int = 120, damper: float | None = 50.0) -> list[dict]:
    """風機運轉中的合成時窗。damper=None 時風門會隨時間變化。"""
    start = datetime(2021, 4, 6, 12, 0, tzinfo=EASTERN)
    window = []
    for i in range(rows):
        position = damper if damper is not None else 10.0 + (i % 30)
        oat, rat = 18.0 + 0.02 * i, 22.0 + 0.01 * (i % 5)
        mat = rat + position / 100 * (oat - rat)
        window.append({
            "timestamp": (start + timedelta(minutes=i)).isoformat(),
            "outdoor_air_temp_c": round(oat, 2),
            "return_air_temp_c": round(rat, 2),
            "mixed_air_temp_c": round(mat, 2),
            "supply_air_temp_c": round(mat - 6.0 + 0.1 * (i % 7), 2),
            "oa_damper_command_pct": position,
            "fan_status": 1,
            "cooling_call": 1 if i % 3 else 0,
        })
    return window


def analysis_request(observations: list[dict], window: str = "test_window") -> dict:
    return {
        "telemetry_dataset_id": "lbnl-rtu-experimental-v1",
        "telemetry_window_id": window,
        "observations": observations,
        "source_evidence_ids": [],
    }


def audit_actions(case_id: str) -> list[str]:
    """這個案件的稽核紀錄（M3 寫的），照順序只取動作名稱。"""
    with db.connect() as conn:
        rows = conn.execute("SELECT action FROM audit_logs WHERE case_id = %s AND module = 'rtu_fault_analysis' "
                            "ORDER BY sequence_no", (case_id,))
        return [row[0] for row in rows]
