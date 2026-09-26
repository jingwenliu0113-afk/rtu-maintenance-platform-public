"""
M5 工單流程｜驗收：不含 LLM 的單次狀態轉換 p95 ≤ 1 秒（docs/05 第 9 節）

量法：用測試資料庫跑 FLOWS 張工單，每張從核准一路走到結案（核准、指派、開始作業、送驗、結案，共 5 次狀態轉換），
每一次從送出 API 請求到拿到回應算一次。不叫模型；用 TestClient，不經過真的網路。
建立草稿（不叫模型）另外記時間，只印出來，給評估報告用（「建立建議＋草稿」裡草稿那一段）。
p95 用 nearest-rank（跟 compare.py 一樣）。

要看數字：
    pytest app/modules/work_order/tests/test_timing.py -q -s
"""

import math
import platform
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.modules.work_order import store

FLOWS = 20
LIMIT_MS = 1000
COMPLETION = {"work_summary": "更換外氣風門致動器連桿", "checklist_results": [{"item": "隔離電源後才施工", "passed": True}],
              "attachments": [], "technician_note": "已連續測試三次開關"}


@pytest.fixture(autouse=True)
def clean_start(use_test_database):
    """從空的測試資料庫開始（不會動到本機的展示資料）。"""


def percentiles(values):
    """p50、p95（nearest-rank）、最大值。"""
    ordered = sorted(values)
    return ordered[len(ordered) // 2], ordered[math.ceil(0.95 * len(ordered)) - 1], ordered[-1]


def logged_in(account_id):
    browser = TestClient(app)
    assert browser.post("/api/v1/demo/session", json={"account_id": account_id}).status_code == 200
    return browser


def test_state_transition_p95_under_one_second():
    supervisor, technician = logged_in("supervisor_a"), logged_in("technician_a")
    steps = [
        (supervisor, "approve", {}),
        (supervisor, "assign", {"assignee_id": "technician_a"}),
        (technician, "start_work", {}),
        (technician, "submit_for_verification", {"completion": COMPLETION}),
        (supervisor, "verify_and_close", {"note": "現場確認正常",
                                          "verification_checklist": [{"item": "現場確認設備恢復正常", "passed": True}]}),
    ]
    times, draft_times = [], []
    for _ in range(FLOWS):
        case_id = str(uuid4())
        store.set_case_state(case_id, "PENDING_ANALYSIS")
        started = time.perf_counter()
        draft = supervisor.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers={"Idempotency-Key": str(uuid4())},
                                json={"title": "檢查 RTU 外氣風門作動", "priority": "high"})
        draft_times.append((time.perf_counter() - started) * 1000)
        work_order_id = draft.json()["data"]["work_order_id"]
        for version, (browser, action, fields) in enumerate(steps, start=1):
            started = time.perf_counter()
            response = browser.post(f"/api/v1/work-orders/{work_order_id}/actions",
                                    headers={"Idempotency-Key": str(uuid4())},
                                    json={"action": action, "expected_version": version, **fields})
            times.append((time.perf_counter() - started) * 1000)
            assert response.status_code == 200, response.text

    p50, p95, top = percentiles(times)
    print(f"\n狀態轉換 {len(times)} 次（{FLOWS} 張工單）：p50 {p50:.1f} 毫秒、p95 {p95:.1f} 毫秒、"
          f"最大 {top:.1f} 毫秒（{platform.platform()}）")
    print("建立草稿 {} 次：p50 {:.1f} 毫秒、p95 {:.1f} 毫秒、最大 {:.1f} 毫秒".format(len(draft_times), *percentiles(draft_times)))
    assert p95 <= LIMIT_MS
