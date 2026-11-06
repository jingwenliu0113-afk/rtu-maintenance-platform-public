"""
M3 的 unknown 和降級判斷交給 M5：用真的接口實測（組長 M3 計畫第 3 項）

這裡不用 conftest 的 m3_analysis 假紀錄：紀錄一律由 M3 真的接口留下，
驗的是「M3 實際存進 fault_analyses 的形狀，M5 讀得到、而且不會當成確定故障」。

- 有報修資料、資料庫沒有感測資料：M3 留 unknown → M5 出「待確認」建議 → 草稿 → 走到結案
- 案件沒有報修資料：M3 一樣留 unknown，但 M5 建議接口三個 ID 都必填，沒有 intake_id 走不下去；
  主管只能手動建草稿（下面照實測的行為寫）
- 降級判斷（rule_based_degraded）：有 label 時 M5 用那個故障的標題和檢查項目，但帶低信心警告；
  都沒中時是 unknown，走跟上面一樣的「待確認」

需要資料庫在跑；測試用的是另一個 _test 資料庫，不會動到展示資料。
"""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.common import db
from app.common.auth import DEMO_ACCOUNTS, current_actor, install_demo_login
from app.common.errors import register_error_handlers
from app.modules.fault_analysis.router import router as m3_router
from app.modules.fault_analysis.tests.conftest import analysis_request, make_window
from app.modules.work_order import agent, baseline, store, upstream
from app.modules.work_order.router import router as m5_router
from app.modules.work_order.tests.conftest import INTAKE, m1_intake, m4_answer

# 一個 app 同時掛 M3 和 M5：紀錄是 M3 接口寫的，建議和工單是 M5 接口做的
app = FastAPI()
register_error_handlers(app)
install_demo_login(app)
app.include_router(m3_router)
app.include_router(m5_router)
client = TestClient(app)

UNKNOWN_TITLE = "RTU 異常待確認（故障分析沒有結果）"
DEGRADED = "rule_based_degraded"
OBSERVED_AT = "2026-09-21T14:00:00+08:00"

COMPLETION = {
    "work_summary": "現場量測後確認風門作動正常",
    "checklist_results": [{"item": "隔離電源後才施工", "passed": True}],
    "attachments": [],
    "technician_note": "已補上現場量測值",
}
FIELDS = {
    "assign": {"assignee_id": "technician_a"},
    "submit_for_verification": {"completion": COMPLETION},
    "verify_and_close": {"note": "現場確認正常", "verification_checklist": [{"item": "空調恢復正常", "passed": True}]},
}
HAPPY_PATH = [
    ("approve", "supervisor_a", "APPROVED"),
    ("assign", "supervisor_a", "ASSIGNED"),
    ("start_work", "technician_a", "IN_PROGRESS"),
    ("submit_for_verification", "technician_a", "PENDING_VERIFICATION"),
    ("verify_and_close", "supervisor_a", "CLOSED"),
]


@pytest.fixture(autouse=True)
def clean_start(use_test_database):
    upstream.reset()
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def act_as(actor_id):
    actor = DEMO_ACCOUNTS[actor_id]
    app.dependency_overrides[current_actor] = lambda: actor


def key_header():
    return {"Idempotency-Key": str(uuid4())}


def new_case():
    case_id = str(uuid4())
    store.set_case_state(case_id, "PENDING_ANALYSIS")
    return case_id


def intake_with_time(case_id):
    """報修資料有設備也有事發時間（conftest 的 m1_intake 沒有事發時間，會停在更前面的原因）。"""
    record_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO case_inputs (case_input_id, case_id, version, data) VALUES (%s, %s, 1, %s)",
                     (record_id, case_id, Jsonb({**INTAKE, "observed_at": OBSERVED_AT})))
    return record_id


def from_telemetry(case_id):
    """M3 真的接口：主管按「用設備資料分析」。"""
    act_as("supervisor_a")
    response = client.post(f"/api/v1/cases/{case_id}/fault-analyses/from-telemetry", headers=key_header())
    assert response.status_code == 201, response.text
    return response.json()


def analyze_window(case_id, observations):
    """M3 真的接口：送一段感測資料分析。"""
    act_as("supervisor_a")
    response = client.post(f"/api/v1/cases/{case_id}/fault-analyses", headers=key_header(),
                           json=analysis_request(observations))
    assert response.status_code == 201, response.text
    return response.json()


def suggest(case_id, intake_id, fault_analysis_id, knowledge_answer_id, method="rule_baseline"):
    act_as("supervisor_a")
    return client.post(f"/api/v1/cases/{case_id}/decision-suggestions", json={
        "intake_id": intake_id, "evidence_ids": [], "fault_analysis_id": fault_analysis_id,
        "knowledge_answer_id": knowledge_answer_id, "method": method})


def draft_from(case_id, suggestion):
    act_as("supervisor_a")
    return client.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key_header(), json={
        "decision_suggestion_id": suggestion["decision_suggestion_id"],
        "title": suggestion["suggested_title"],
        "priority": suggestion["suggested_priority"],
        "description": suggestion["description"],
        "recommended_actions": suggestion["suggested_actions"],
        "safety_notes": suggestion["safety_notes"],
    })


def walk_to_closed(work_order):
    """主管和技師照常走完：核准、指派、作業、送驗、結案。"""
    version = work_order["version"]
    for action, actor_id, next_state in HAPPY_PATH:
        act_as(actor_id)
        response = client.post(f"/api/v1/work-orders/{work_order['work_order_id']}/actions", headers=key_header(),
                               json={"action": action, "expected_version": version, **FIELDS.get(action, {})})
        assert response.status_code == 200, response.text
        assert response.json()["data"]["case_state"] == next_state
        version = response.json()["data"]["version"]


def without_cooling(window):
    return [{key: value for key, value in row.items() if key != "cooling_call"} for row in window]


def cold_window_damper_at_min():
    """外氣夠冷但風門一直停在最小開度：沒有冷卻資料時 R3 成立（同 M3 的降級測試）。"""
    window = make_window(damper=10.0)
    for row in window:
        row["outdoor_air_temp_c"] = round(row["outdoor_air_temp_c"] - 12.0, 2)
        ra, oa = row["return_air_temp_c"], row["outdoor_air_temp_c"]
        row["mixed_air_temp_c"] = round(ra + 0.1 * (oa - ra), 2)
        row["supply_air_temp_c"] = round(row["mixed_air_temp_c"] - 6.0, 2)
    return window


def assert_is_pending_confirmation(data):
    """M5 把 unknown 當「待確認」：不是任何確定的故障。"""
    assert data["suggested_title"] == UNKNOWN_TITLE
    assert data["suggested_priority"] == "medium"
    assert data["suggested_actions"] == list(baseline.GENERAL_CHECKLIST)
    assert "fault_label" in data["fields_to_complete"]
    assert data["warning_codes"][:2] == ["low_confidence", "missing_upstream_data"]
    assert f"故障分析：{baseline.MISSING}" in data["description"]


# ---------- 有報修資料、資料庫沒有感測資料 ----------

def test_real_unknown_record_shape_that_m5_reads():
    """M3 接口留下的紀錄長這樣，M5 用 upstream.get 讀得到，內容就是 unknown、沒有信心分數。"""
    case_id = new_case()
    intake_with_time(case_id)
    body = from_telemetry(case_id)
    assert body["status"] == "needs_review" and body["needs_human_review"] is True
    record = upstream.get("fault_analysis", body["data"]["fault_analysis_id"], case_id)
    assert record["version"] == body["model_version"]
    data = record["data"]
    assert (data["label"], data["confidence"], data["method"]) == ("unknown", None, "none")
    assert data["abstention_reason"].startswith("找不到感測資料：")
    assert "資料庫沒有 TPE-01 RTU-03 的感測資料" in data["abstention_reason"]


def test_no_telemetry_unknown_becomes_generic_suggestion_and_closes():
    """規則版：unknown 不會 500，建議是「待確認」，主管照常建草稿、核准，一路走到結案。"""
    case_id = new_case()
    intake_id = intake_with_time(case_id)
    fault_analysis_id = from_telemetry(case_id)["data"]["fault_analysis_id"]
    response = suggest(case_id, intake_id, fault_analysis_id, m4_answer(case_id))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "needs_review" and body["needs_human_review"] is True
    assert_is_pending_confirmation(body["data"])

    draft = draft_from(case_id, body["data"])
    assert draft.status_code == 201, draft.text
    assert draft.json()["warnings"], "草稿上要看得到警告"
    assert "missing_upstream_data" in draft.json()["data"]["warning_codes"]
    cited = {(ref["record_type"], ref["id"]) for ref in draft.json()["evidence"]}
    assert ("fault_analysis", fault_analysis_id) in cited
    walk_to_closed(draft.json()["data"])
    assert store.require_case(case_id) == "CLOSED"


def test_unknown_with_knowledge_refusal_warns_about_both():
    """M4 也沒有依據：unknown 和手冊不足兩個警告都留著，優先級一樣是 medium。"""
    case_id = new_case()
    intake_id = intake_with_time(case_id)
    fault_analysis_id = from_telemetry(case_id)["data"]["fault_analysis_id"]
    response = suggest(case_id, intake_id, fault_analysis_id, m4_answer(case_id, "insufficient_evidence"))
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert_is_pending_confirmation(data)
    assert "knowledge_insufficient" in data["warning_codes"]


def test_ai_path_falls_back_to_the_same_template_when_model_is_down():
    """預設走 AI 版；模型不能用時改用固定模板，內容一樣是「待確認」。"""
    case_id = new_case()
    intake_id = intake_with_time(case_id)
    fault_analysis_id = from_telemetry(case_id)["data"]["fault_analysis_id"]
    response = suggest(case_id, intake_id, fault_analysis_id, m4_answer(case_id), method="llm")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert_is_pending_confirmation(data)
    assert data["fallback_used"] is True


def test_model_input_shows_unknown_label_from_the_real_record():
    """交給模型的輸入：status 仍是 success（代表 M3 有產出紀錄，agent.py 有註明），靠 label 表達判斷不出來。"""
    case_id = new_case()
    intake_id = intake_with_time(case_id)
    fault_analysis_id = from_telemetry(case_id)["data"]["fault_analysis_id"]
    knowledge_answer_id = m4_answer(case_id)
    agent_input = agent.build_input(upstream.get("intake", intake_id, case_id),
                                    upstream.get("fault_analysis", fault_analysis_id, case_id),
                                    upstream.get("knowledge_answer", knowledge_answer_id, case_id))
    fault = agent_input["upstream"]["fault_analysis"]
    assert (fault["status"], fault["label"], fault["confidence"]) == ("success", "unknown", None)
    assert agent_input["minimum_priority"] == "medium"


# ---------- 報修資料缺事發時間：一樣是 unknown，M5 一樣走得下去 ----------

def test_intake_without_observed_at_also_flows_through():
    case_id = new_case()
    intake_id = m1_intake(case_id)
    body = from_telemetry(case_id)
    assert "報修資料沒有事發時間" in body["data"]["abstention_reason"]
    response = suggest(case_id, intake_id, body["data"]["fault_analysis_id"], m4_answer(case_id))
    assert response.status_code == 200, response.text
    assert_is_pending_confirmation(response.json()["data"])


# ---------- 案件沒有報修資料 ----------

def test_case_without_intake_still_leaves_unknown_record():
    case_id = new_case()
    body = from_telemetry(case_id)
    assert body["status"] == "needs_review"
    assert "這個案件還沒有報修資料" in body["data"]["abstention_reason"]
    record = upstream.get("fault_analysis", body["data"]["fault_analysis_id"], case_id)
    assert record["data"]["label"] == "unknown"


def test_suggestion_cannot_be_made_without_an_intake_record():
    """實際行為：M5 建議接口 intake_id 必填。沒有報修資料就沒有 ID 可給：沒帶 400，亂帶 404，都不是 500。"""
    case_id = new_case()
    fault_analysis_id = from_telemetry(case_id)["data"]["fault_analysis_id"]
    knowledge_answer_id = m4_answer(case_id)
    act_as("supervisor_a")
    missing = client.post(f"/api/v1/cases/{case_id}/decision-suggestions", json={
        "evidence_ids": [], "fault_analysis_id": fault_analysis_id, "knowledge_answer_id": knowledge_answer_id,
        "method": "rule_baseline"})
    assert missing.status_code == 400, missing.text

    made_up = suggest(case_id, str(uuid4()), fault_analysis_id, knowledge_answer_id)
    assert made_up.status_code == 404, made_up.text
    assert made_up.json()["error"]["code"] == "RECORD_NOT_FOUND"
    assert made_up.json()["error"]["details"]["record_type"] == "intake"


def test_manual_draft_can_still_cite_the_unknown_record_and_close():
    """沒有報修資料走不了建議，但主管手動建草稿、引用這筆 unknown 紀錄，可以照常走到結案。"""
    case_id = new_case()
    body = from_telemetry(case_id)
    fault_analysis_id = body["data"]["fault_analysis_id"]
    act_as("supervisor_a")
    draft = client.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key_header(), json={
        "title": UNKNOWN_TITLE, "priority": "medium", "description": "沒有報修資料，由主管手動建立",
        "recommended_actions": list(baseline.GENERAL_CHECKLIST), "safety_notes": [],
        "evidence_refs": [{"type": "record", "record_type": "fault_analysis", "id": fault_analysis_id,
                           "version": body["model_version"]}]})
    assert draft.status_code == 201, draft.text
    assert draft.json()["data"]["decision_suggestion_id"] is None
    walk_to_closed(draft.json()["data"])
    assert store.require_case(case_id) == "CLOSED"


# ---------- 降級判斷（整段沒有 cooling_call） ----------

def test_degraded_r1_hit_keeps_fault_title_with_low_confidence_warning():
    """R1 中：M5 用「風門」那條規則的標題和檢查項目（高優先級），靠低信心警告提醒主管，不是待確認。"""
    case_id = new_case()
    intake_id = m1_intake(case_id)
    analysis = analyze_window(case_id, without_cooling(make_window()))["data"]
    assert (analysis["label"], analysis["method"]) == ("oa_damper_stuck", DEGRADED)
    stored = upstream.get("fault_analysis", analysis["fault_analysis_id"], case_id)["data"]   # M5 讀到的就是這份
    assert stored["low_confidence"] is True and stored["confidence"] is None

    response = suggest(case_id, intake_id, analysis["fault_analysis_id"], m4_answer(case_id))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "needs_review" and body["needs_human_review"] is True
    data = body["data"]
    rule = baseline.FAULT_RULES["oa_damper_stuck"]
    assert (data["suggested_title"], data["suggested_priority"]) == (rule["title"], "high")
    assert data["suggested_actions"] == list(rule["checklist"])
    assert data["warning_codes"] == ["low_confidence"]
    assert "fault_label" not in data["fields_to_complete"]
    assert "信心不足" in data["description"]

    draft = draft_from(case_id, data)
    assert draft.status_code == 201, draft.text
    assert "low_confidence" in draft.json()["data"]["warning_codes"]
    walk_to_closed(draft.json()["data"])
    assert store.require_case(case_id) == "CLOSED"


def test_degraded_r3_hit_is_raised_to_at_least_medium():
    case_id = new_case()
    intake_id = m1_intake(case_id)
    analysis = analyze_window(case_id, without_cooling(cold_window_damper_at_min()))["data"]
    assert (analysis["label"], analysis["method"]) == ("incorrect_economizer_setpoint", DEGRADED)
    response = suggest(case_id, intake_id, analysis["fault_analysis_id"], m4_answer(case_id))
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    rule = baseline.FAULT_RULES["incorrect_economizer_setpoint"]
    assert (data["suggested_title"], data["suggested_priority"]) == (rule["title"], "medium")
    assert "low_confidence" in data["warning_codes"]


def test_degraded_without_hit_is_treated_like_unknown():
    """風門有動、R1 R3 都沒中：降級判斷回 unknown，M5 走「待確認」。"""
    case_id = new_case()
    intake_id = m1_intake(case_id)
    analysis = analyze_window(case_id, without_cooling(make_window(damper=None)))["data"]
    assert (analysis["label"], analysis["method"]) == ("unknown", DEGRADED)
    response = suggest(case_id, intake_id, analysis["fault_analysis_id"], m4_answer(case_id))
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert_is_pending_confirmation(data)
