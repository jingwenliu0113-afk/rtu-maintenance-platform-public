"""
Golden Case 整條流程｜測試骨架（docs/06 第 9 節；docs/08 G2：同一個 case_id 從建立案件走到主管結案）

照 fixtures/golden_case_001 的劇本，用同一個 case_id 從報修走到結案，能呼叫主程式上真的 API 的都呼叫真的。
還沒接上主程式、或還沒接上資料庫的模組，先用「替身」頂著，或先略過；HOW 寫著每一步現在怎麼跑、之後要換成什麼。
模組接上以後，把那一步換成真的 API（組長負責；組員的 PR 讓這裡變紅，代表 API 跟劇本對不上，找組長）。

需要資料庫在跑（docker compose up -d）；用的是 _test 資料庫。
    pytest tests/e2e -q
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.common import audit, case_state, db
from app.common.auth import DEMO_ACCOUNTS
from app.main import app
from app.modules.knowledge import index
from app.modules.knowledge.tests.synthetic_corpus import write_corpus

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = json.loads((ROOT / "fixtures/golden_case_001/golden_case.json").read_text(encoding="utf-8"))

# 劇本的每一步現在怎麼跑：(模組, 方式, 說明)。方式：API（真的網址）、共用介面、替身、略過
HOW = {
    1: ("M1", "替身", "直接在資料庫建立案件；M1 的 POST /api/v1/cases 接上資料庫後（M1 第 8 步），改呼叫它"),
    2: ("M1", "共用介面", "報修者用 case_state 送出報修；M1 的 intake/submit 做好後，改呼叫它"),
    3: ("M2", "略過", "M2 還沒接上主程式；接上後上傳 inputs/m2_panel_alarm_E07.png，檢查警報碼和讀數"),
    4: ("M3", "API", "主管送 2 小時的感測資料給 POST /api/v1/cases/{case_id}/fault-analyses（先用風門卡在全開的合成資料）；"
                     "M3 放進 Golden Case 的感測片段後，改送那個檔"),
    5: ("M4", "API", "主管呼叫 POST /api/v1/cases/{case_id}/knowledge-queries（規則版：全文檢索前 5 段原文）；"
                     "自動檢查上沒有手冊 PDF，先用 M4 的合成迷你手冊建索引，Mac 上用真的索引"),
    6: ("M5", "API", "主管建立工單草稿"),
    7: ("M5", "API", "主管核准"),
    8: ("M5", "API", "指派、技師開始作業、填完工回報送驗"),
    9: ("M5", "API", "主管驗證結案；整合頁看得到完整時間線"),
}

COMPLETION = {"work_summary": "調整外氣風門致動器連桿並測試開關", "checklist_results": [{"item": "隔離電源後才施工", "passed": True}],
              "attachments": [], "technician_note": "風門可以正常開到 100%"}


@pytest.fixture(autouse=True)
def clean_start(use_test_database):
    """每個測試都從空的測試資料庫開始。"""


def step(number):
    return next(item for item in GOLDEN["steps"] if item["step"] == number)


def login(account_id):
    browser = TestClient(app)
    assert browser.post("/api/v1/demo/session", json={"account_id": account_id}).status_code == 200
    return browser


def key():
    return {"Idempotency-Key": str(uuid4())}


def stuck_damper_window():
    """外氣風門卡在全開的 2 小時感測資料（每分鐘一筆，docs/03 第 4.2 節的欄位）。M3 放進 Golden Case 感測片段後換成那個檔。"""
    start = datetime(2021, 4, 6, 12, 0, tzinfo=timezone(timedelta(hours=-4)))
    observations = [{"timestamp": (start + timedelta(minutes=i)).isoformat(), "outdoor_air_temp_c": 22.0 + 0.01 * i,
                     "return_air_temp_c": 20.3, "mixed_air_temp_c": 21.9 + 0.01 * i,
                     "supply_air_temp_c": 12.4 + 0.1 * (i % 3), "oa_damper_command_pct": 100.0,
                     "fan_status": 1, "cooling_call": 1, "economizer_enabled": 1} for i in range(120)]
    return {"telemetry_dataset_id": "lbnl-rtu-experimental-v1", "telemetry_window_id": "golden-case-001",
            "observations": observations, "source_evidence_ids": []}


def test_every_golden_case_step_is_covered():
    """劇本的 9 個步驟在這裡都有寫現在怎麼跑，模組也對得上。"""
    assert {item["step"]: item["module"] for item in GOLDEN["steps"]} == {number: how[0] for number, how in HOW.items()}


def test_golden_case_walks_to_closed(tmp_path):
    """同一個 case_id 照劇本的狀態順序走到結案；M1 和 M5 的紀錄在同一條稽核鏈上；整合頁看得到。"""
    intake = step(2)["expected"]["fields"]

    # 步驟 1（替身）：建立案件
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state, reporter_id, site_code, case_code) "
                     "VALUES (%s, 'INTAKE_DRAFT', 'reporter_a', %s, 'GC0001')", (case_id, intake["site_code"]))

    # 步驟 2（共用介面）：報修者送出報修
    case_state.transition(case_id, "submit_intake", DEMO_ACCOUNTS["reporter_a"], str(uuid4()), module="intake",
                          idempotency_key=str(uuid4()))

    # 步驟 3（略過）：M2 還沒接上主程式

    # 步驟 4（API）：M3 故障分析，只有主管可以執行
    supervisor, technician = login("supervisor_a"), login("technician_a")
    analysis = supervisor.post(f"/api/v1/cases/{case_id}/fault-analyses", headers=key(), json=stuck_damper_window())
    assert analysis.status_code == 201, analysis.text
    assert (analysis.json()["case_id"], analysis.json()["data"]["label"]) == (case_id, step(4)["expected"]["label"])

    # 步驟 5（API）：M4 查手冊（規則版），主管查；自動檢查上沒有手冊 PDF，先用合成迷你手冊建索引
    index.build_index("golden_case", *write_corpus(tmp_path / "m4_corpus"))
    knowledge = supervisor.post(f"/api/v1/cases/{case_id}/knowledge-queries", headers=key(),
                                json={"query": step(5)["input"]["question"]})
    assert knowledge.status_code == 201, knowledge.text
    assert (knowledge.json()["case_id"], knowledge.json()["data"]["answer_status"]) == (
        case_id, step(5)["expected"]["answer_status"])

    # 步驟 6～9（API）：M5 建立草稿、核准、指派、作業、送驗、結案
    draft =supervisor.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key(),
                            json={"title": "檢查 RTU-02 外氣風門作動", "priority": "high"})
    assert draft.status_code == 201, draft.text
    work_order_id = draft.json()["data"]["work_order_id"]
    actions = [
        (supervisor, "approve", {"note": "已核對報修、分析與手冊引用"}),
        (supervisor, "assign", {"assignee_id": "technician_a"}),
        (technician, "start_work", {}),
        (technician, "submit_for_verification", {"completion": COMPLETION}),
        (supervisor, "verify_and_close", {"note": "現場確認送風與通風恢復正常",
                                          "verification_checklist": [{"item": "現場確認設備恢復正常", "passed": True}]}),
    ]
    for version, (browser, action, fields) in enumerate(actions, start=1):
        response = browser.post(f"/api/v1/work-orders/{work_order_id}/actions", headers=key(),
                                json={"action": action, "expected_version": version, **fields})
        assert response.status_code == 200, (action, response.text)

    # 狀態照劇本的順序走
    expected_states = []
    for item in GOLDEN["steps"]:
        for state in item["expected"].get("case_states", []):
            if not expected_states or expected_states[-1] != state:
                expected_states.append(state)
    with db.connect() as conn:
        rows = conn.execute("SELECT from_state, to_state FROM state_transitions WHERE case_id = %s ORDER BY created_at",
                            (case_id,)).fetchall()
    assert [rows[0][0]] + [to_state for _, to_state in rows] == expected_states

    # 同一條稽核鏈、整合頁看得到
    events = audit.list_with_module(case_id)
    assert {module for module, _ in events} >= {"intake", "work_order_decision"}
    assert audit.verify_chain([event for _, event in events])
    page = supervisor.get(f"/demo/cases/{case_id}")
    assert page.status_code == 200 and case_id in page.text
