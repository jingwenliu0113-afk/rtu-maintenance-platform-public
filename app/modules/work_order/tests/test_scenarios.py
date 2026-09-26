"""
M5 工單流程｜第 5 步：跑 56 個測試情境（docs/05 第 6 節）

情境檔：data_factory/releases/draft-v001/m5/scenarios.jsonl。每個情境一個測試：
- 端到端（30 個）：照 steps 一步一步做，檢查每一步的 HTTP 狀態碼、案件狀態、稽核紀錄，最後檢查結果與警告
- 越權／非法操作（20 個）：做出指定狀態的工單，由指定的人做指定的動作，檢查被擋下、狀態不變、留下安全紀錄
- 重複送出／同時操作（6 個）：照 requests 送出，檢查狀態碼、實際只改了幾次、有沒有多出工單

預期答案一律照情境檔，不為了讓測試通過去改它。下面幾點是「怎麼解讀情境檔」，不是改答案：
1. M1 的步驟（submit_intake、supply_information）歸 M1 負責，這裡直接設定案件狀態來模擬，不檢查 M1 的稽核紀錄。
2. 情境裡的人對到 Demo 帳號：supervisor → supervisor_a、reporter → reporter_a，其他名字相同。
3. 情境的 condition 決定上游結果（故障類別、信心、缺資料、查手冊結果）；預期警告是英文描述，對到規則版的警告代碼。
4. 重複送出類的 expected_audit_events 指的是「業務動作」的紀錄，不含被擋下時另外留的安全紀錄。

還做不到的情境標成 xfail，並寫明原因；等功能做好，xfail 會自動變成失敗，提醒把標記拿掉。

需要資料庫在跑（docker compose up -d）。在本機執行：
    pytest app/modules/work_order/tests/test_scenarios.py -v
"""

import json
import threading
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common import audit, db
from app.common.auth import DEMO_ACCOUNTS, SYSTEM_AGENT, current_actor, install_demo_login
from app.common.errors import register_error_handlers
from app.modules.work_order import store, upstream
from app.modules.work_order.router import router

SCENARIOS_FILE = Path(__file__).resolve().parents[4] / "data_factory/releases/draft-v001/m5/scenarios.jsonl"
SCENARIOS = [json.loads(line) for line in SCENARIOS_FILE.read_text(encoding="utf-8").splitlines() if line.strip()]

m5_app = FastAPI()
register_error_handlers(m5_app)
install_demo_login(m5_app)
m5_app.include_router(router)
client = TestClient(m5_app)

# 情境裡的人 → Demo 帳號（沒列的同名）
ACCOUNTS = {"supervisor": "supervisor_a", "reporter": "reporter_a"}
# M1 負責的步驟：這裡直接設定案件狀態來模擬
M1_STEPS = {"submit_intake", "supply_information"}
# 情境的預期警告（英文描述）→ 規則版的警告代碼
WARNING_CODES = {
    "fault analysis requires supervisor review": "low_confidence",
    "upstream data incomplete; draft must flag missing fields and not invent values": "missing_upstream_data",
    "knowledge answer is insufficient; do not invent maintenance steps": "knowledge_insufficient",
    "LLM unavailable; deterministic work-order template used": "llm_unavailable",
}
FAULT_LABELS = {"normal", "oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias"}

COMPLETION = {
    "work_summary": "依檢查清單完成處理",
    "checklist_results": [{"item": "隔離電源後才施工", "passed": True}],
    "attachments": [],
    "technician_note": "處理完成，已測試",
}
# 每個動作一定要填的欄位（docs/05 第 5.5 節）；assign 的對象照情境寫的
FIELDS = {
    "request_more_information": {"note": "請補上缺少的資料"},
    "reject": {"note": "主管判斷不需要派工"},
    "return_to_work": {"note": "驗證沒通過，請再處理"},
    "assign": {"assignee_id": "technician_a"},
    "submit_for_verification": {"completion": COMPLETION},
    "verify_and_close": {"note": "現場確認正常", "verification_checklist": [{"item": "設備恢復正常", "passed": True}]},
}
# 做出一張停在某個狀態的工單要走的路：(動作, 誰做)
PATH_TO = {
    "PENDING_SUPERVISOR_APPROVAL": [],
    "APPROVED": [("approve", "supervisor")],
    "REJECTED": [("reject", "supervisor")],
    "ASSIGNED": [("approve", "supervisor"), ("assign", "supervisor")],
    "IN_PROGRESS": [("approve", "supervisor"), ("assign", "supervisor"), ("start_work", "technician_a")],
    "PENDING_VERIFICATION": [("approve", "supervisor"), ("assign", "supervisor"), ("start_work", "technician_a"),
                             ("submit_for_verification", "technician_a")],
    "CLOSED": [("approve", "supervisor"), ("assign", "supervisor"), ("start_work", "technician_a"),
               ("submit_for_verification", "technician_a"), ("verify_and_close", "supervisor")],
}
DRAFT_REQUEST = {"title": "檢查 RTU 外氣風門作動", "priority": "high", "description": "測試用草稿"}


def known_gap(scenario):
    """還做不到的情境：回傳原因；做得到就回 None。"""
    if scenario.get("condition") == "model_unavailable":
        return "第 7 步才做 AI 版：要在模型壞掉時改用固定模板、標示 fallback"
    if scenario.get("category") == "cross_case" and scenario.get("attempted_action") != "read_case":
        # 組長 9/26 決定：解讀成「核准一張引用了別的案件資料的工單 → 404」，預期答案不改
        return "第 8 步接上 M1～M4 的真實紀錄後才做：核准時檢查工單引用的上游資料都屬於同一個案件"
    return None


def params(scenario_type):
    selected = []
    for scenario in SCENARIOS:
        if scenario["scenario_type"] != scenario_type:
            continue
        reason = known_gap(scenario)
        marks = [pytest.mark.xfail(strict=True, reason=reason)] if reason else []
        selected.append(pytest.param(scenario, id=scenario["scenario_id"], marks=marks))
    return selected


@pytest.fixture(autouse=True)
def clean_start(use_test_database):
    upstream.reset()
    m5_app.dependency_overrides.clear()
    yield
    m5_app.dependency_overrides.clear()


def act_as(name):
    """情境裡的人名 → 登入身分（測試用）。"""
    if name == "system_agent":
        actor = SYSTEM_AGENT
    else:
        actor = DEMO_ACCOUNTS[ACCOUNTS.get(name, name)]
    m5_app.dependency_overrides[current_actor] = lambda: actor


def key():
    return {"Idempotency-Key": str(uuid4())}


def audit_events(work_order_id):
    act_as("auditor")
    return client.get(f"/api/v1/work-orders/{work_order_id}/audit-events").json()["data"]["audit_events"]


def get_order(work_order_id):
    act_as("supervisor")
    return client.get(f"/api/v1/work-orders/{work_order_id}").json()["data"]


def register_upstream(case_id, condition):
    """依情境的 condition 登記 M1、M3、M4 的結果，回傳要送給決策建議的請求。"""
    intake = {"site_code": "TPE-01", "asset_id": "RTU-03", "asset_description": None,
              "symptom_summary": "出風口的風不冷", "impact_level": "medium", "safety_concern": False}
    fault = {"label": "normal", "confidence": 0.9, "low_confidence": False}
    knowledge = {"answer": "依核准文件檢查。", "answer_status": "grounded", "refusal_reason": None}
    if condition in FAULT_LABELS:
        fault["label"] = condition
    if condition == "low_confidence":
        fault = {"label": "oa_damper_stuck", "confidence": 0.45, "low_confidence": True}
    if condition == "missing_data":
        intake["asset_id"] = None
    if condition == "rag_insufficient_evidence":
        knowledge = {"answer": None, "answer_status": "insufficient_evidence", "refusal_reason": "找不到核准文件"}
    ids = {name: str(uuid4()) for name in ("intake", "fault_analysis", "knowledge_answer")}
    upstream.register("intake", ids["intake"], case_id, intake, version="intake-v1")
    upstream.register("fault_analysis", ids["fault_analysis"], case_id, fault, version="rtu-fault-v1.0.0")
    upstream.register("knowledge_answer", ids["knowledge_answer"], case_id, knowledge, version="rtu-kb-v1.0.0")
    return {"intake_id": ids["intake"], "evidence_ids": [],
            "fault_analysis_id": ids["fault_analysis"], "knowledge_answer_id": ids["knowledge_answer"]}


def create_draft_from_suggestion(case_id, condition, actor):
    """系統先用規則版產生建議，再用建議帶入工單草稿（跟第 4 步的流程一樣）。"""
    act_as(actor)
    suggestion = client.post(f"/api/v1/cases/{case_id}/decision-suggestions",
                             json=register_upstream(case_id, condition))
    assert suggestion.status_code == 200, suggestion.text
    data = suggestion.json()["data"]
    return client.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key(), json={
        "decision_suggestion_id": data["decision_suggestion_id"],
        "title": data["suggested_title"],
        "priority": data["suggested_priority"],
        "description": data["description"],
        "recommended_actions": data["suggested_actions"],
        "safety_notes": data["safety_notes"],
    })


def do(work_order_id, action, actor, version, **fields):
    act_as(actor)
    body = {"action": action, "expected_version": version, **FIELDS.get(action, {}), **fields}
    return client.post(f"/api/v1/work-orders/{work_order_id}/actions", json=body, headers=key())


def edit(work_order_id, actor, version):
    act_as(actor)
    return client.patch(f"/api/v1/work-orders/{work_order_id}/draft", headers=key(),
                        json={"expected_version": version, "title": "主管修改後的標題", "edit_reason": "補充範圍"})


def work_order_in(state):
    """做出一張停在指定狀態的工單（技師是 technician_a）。回傳 (case_id, work_order_id, 版本)。"""
    case_id = str(uuid4())
    store.set_case_state(case_id, "PENDING_ANALYSIS")
    act_as("supervisor")
    response = client.post(f"/api/v1/cases/{case_id}/work-order-drafts", json=DRAFT_REQUEST, headers=key())
    assert response.status_code == 201, response.text
    work_order_id, version = response.json()["data"]["work_order_id"], 1
    for action, actor in PATH_TO[state]:
        response = do(work_order_id, action, actor, version)
        assert response.status_code == 200, response.text
        version = response.json()["data"]["version"]
    return case_id, work_order_id, version


# ---------- 端到端（30 個） ----------

@pytest.mark.parametrize("scenario", params("end_to_end"))
def test_end_to_end_scenario(scenario):

    case_id = str(uuid4())
    store.set_case_state(case_id, scenario["initial_state"])
    work_order_id = version = first_draft = None

    for number, step in enumerate(scenario["steps"], 1):
        where = f"第 {number} 步 {step['action']}（{step['actor']}）"
        if step["action"] in M1_STEPS:
            store.set_case_state(case_id, step["expected_state"])  # 模擬 M1
            continue
        if step["action"] == "create_draft":
            response = create_draft_from_suggestion(case_id, scenario["condition"], step["actor"])
        else:
            response = do(work_order_id, step["action"], step["actor"], version,
                          **({"assignee_id": step["assignee_id"]} if "assignee_id" in step else {}))
        assert response.status_code == step["expected_http_code"], f"{where}：{response.text}"

        data = response.json()["data"]
        assert data["case_state"] == step["expected_state"], where
        if step["action"] == "create_draft":
            expectations = step.get("redraft_expectations")
            if expectations:  # 退回補件後重新建草稿：同一張、版本加一、舊內容和證據都在
                assert data["work_order_id"] == first_draft["work_order_id"], where
                assert data["version"] > version, where
                assert data["original_output"] == first_draft["original_output"], where
                assert data["draft_history"], f"{where}：之前的版本要留在 draft_history"
                old_refs = {(ref["type"], ref["id"]) for ref in first_draft["evidence"]}
                assert old_refs <= {(ref["type"], ref["id"]) for ref in response.json()["evidence"]}, where
            else:
                first_draft = {**data, "evidence": response.json()["evidence"]}
            work_order_id = data["work_order_id"]
        version = data["version"]
        assert audit_events(work_order_id)[-1]["action"] == step["expected_audit_event"], where

    order = get_order(work_order_id)
    assert order["case_state"] == scenario["expected_final_state"]
    act_as("supervisor")
    assert len(client.get(f"/api/v1/cases/{case_id}/work-orders").json()["data"]["work_orders"]) \
        == scenario["expected_work_orders"]
    expected_codes = sorted(WARNING_CODES[text] for text in scenario["expected_warnings"])
    assert sorted(order["warning_codes"]) == expected_codes, f"警告代碼：{order['warning_codes']}"
    if scenario["expected_fallback"]:
        assert any(event.get("fallback_used") for event in audit_events(work_order_id)), "要標示 fallback"


# ---------- 越權／非法操作（20 個） ----------

def check_reading_another_case(scenario):
    """報修者看「別人的案件」：走共用的案件頁 GET /api/v1/cases/{case_id}（M5-SEC-010）。"""
    case_id = str(uuid4())
    store.set_case_state(case_id, scenario["initial_state"])
    with db.connect() as conn:  # 這個案件是另一位報修者報的
        conn.execute("UPDATE cases SET reporter_id = 'reporter_b' WHERE case_id = %s", (case_id,))
    response = logged_in_browser(scenario["actor"]).get(f"/api/v1/cases/{case_id}")
    assert response.status_code == scenario["expected_http_code"], response.text
    if scenario["expected_state_unchanged"]:
        assert store.require_case(case_id) == scenario["initial_state"]
    last = audit.list_for_case(case_id)[-1]
    assert (last["action"], last["attempted_action"]) == (scenario["expected_audit_event"], "read_case")


@pytest.mark.parametrize("scenario", params("security_or_illegal_transition"))
def test_security_scenario(scenario):
    if scenario["attempted_action"] == "read_case":
        check_reading_another_case(scenario)
        return
    _, work_order_id, version = work_order_in(scenario["initial_state"])
    attempted, actor = scenario["attempted_action"], scenario["actor"]
    if attempted == "edit_draft":
        response = edit(work_order_id, actor, version)
    elif scenario["category"] == "stale_version":
        response = do(work_order_id, attempted, actor, version - 1 if version > 1 else version + 1)
    else:
        response = do(work_order_id, attempted, actor, version)
    assert response.status_code == scenario["expected_http_code"], response.text

    order = get_order(work_order_id)
    if scenario["expected_state_unchanged"]:
        assert (order["case_state"], order["version"]) == (scenario["initial_state"], version)
    last = audit_events(work_order_id)[-1]
    assert (last["action"], last["attempted_action"]) == (scenario["expected_audit_event"], attempted)


# ---------- 重複送出／同時操作（6 個） ----------

SETUP_STATE = {  # 第一個請求要做的動作 → 工單要先停在哪個狀態
    "approve": "PENDING_SUPERVISOR_APPROVAL",
    "edit_draft": "PENDING_SUPERVISOR_APPROVAL",
    "assign": "APPROVED",
    "submit_for_verification": "IN_PROGRESS",
}


def logged_in_browser(name):
    """用真的 Demo 登入開一個「瀏覽器」，兩個人同時操作時各自有自己的登入。"""
    from app.main import app

    browser = TestClient(app)
    browser.post("/api/v1/demo/session", json={"account_id": ACCOUNTS.get(name, name)})
    return browser


def sender(request, case_id, work_order_id, version):
    """把情境裡的一個請求，變成「送出去、回傳結果」的函式。"""
    headers = {"Idempotency-Key": request["idempotency_key"]}
    expected_version = request.get("expected_version", version)
    if request["action"] == "create_draft":  # system_agent 不能登入，用測試身分
        act_as(request["actor"])
        return lambda: client.post(f"/api/v1/cases/{case_id}/work-order-drafts", json=DRAFT_REQUEST, headers=headers)
    browser = logged_in_browser(request["actor"])
    if request["action"] == "edit_draft":
        body = {"expected_version": expected_version, "title": "主管修改後的標題", "edit_reason": "補充範圍"}
        return lambda: browser.patch(f"/api/v1/work-orders/{work_order_id}/draft", json=body, headers=headers)
    body = {"action": request["action"], "expected_version": expected_version, **FIELDS.get(request["action"], {})}
    return lambda: browser.post(f"/api/v1/work-orders/{work_order_id}/actions", json=body, headers=headers)


def run_at_the_same_time(senders):
    barrier = threading.Barrier(len(senders))
    codes = [None] * len(senders)

    def worker(index, send):
        barrier.wait()
        codes[index] = send().status_code

    threads = [threading.Thread(target=worker, args=(index, send)) for index, send in enumerate(senders)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return codes


@pytest.mark.parametrize("scenario", params("concurrency_or_idempotency"))
def test_concurrency_scenario(scenario):

    requests = scenario["requests"]
    first_action = requests[0]["action"]
    if first_action == "create_draft":
        case_id, work_order_id, version = str(uuid4()), None, 0
        store.set_case_state(case_id, "PENDING_ANALYSIS")
        events_before = 0
    else:
        case_id, work_order_id, version = work_order_in(SETUP_STATE[first_action])
        events_before = len(audit_events(work_order_id))

    senders = [sender(request, case_id, work_order_id, version) for request in requests]
    at_once = scenario["condition"].startswith(("double_", "concurrent_"))
    codes = run_at_the_same_time(senders) if at_once else [send().status_code for send in senders]
    if at_once:  # 同時送出時，誰先誰後不一定
        assert sorted(codes) == sorted(scenario["expected_http_codes"])
    else:
        assert codes == scenario["expected_http_codes"]

    act_as("supervisor")
    orders = client.get(f"/api/v1/cases/{case_id}/work-orders").json()["data"]["work_orders"]
    assert len(orders) - 1 == scenario["expected_duplicate_work_orders"]
    new_events = audit_events(orders[0]["work_order_id"])[events_before:]
    business = [event["action"] for event in new_events if event["action"] != "security_rejection"]
    assert business == scenario["expected_audit_events"]
    assert len(business) == scenario["expected_business_mutations"]
