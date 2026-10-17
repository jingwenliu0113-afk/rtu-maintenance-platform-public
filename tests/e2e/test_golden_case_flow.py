"""
Golden Case 整條流程｜測試骨架（docs/06 第 9 節；docs/08 G2：同一個 case_id 從建立案件走到主管結案）

照 fixtures/golden_case_001 的劇本，用同一個 case_id 從報修走到結案，能呼叫主程式上真的 API 的都呼叫真的。
還沒接上主程式、或還沒接上資料庫的模組，先用「替身」頂著，或先略過；HOW 寫著每一步現在怎麼跑、之後要換成什麼。
模組接上以後，把那一步換成真的 API（組長負責；組員的 PR 讓這裡變紅，代表 API 跟劇本對不上，找組長）。

需要資料庫在跑（docker compose up -d）；用的是 _test 資料庫。
    pytest tests/e2e -q
"""

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.common import audit, db
from app.main import app
from app.modules.evidence_ocr import evidence_store
from app.modules.knowledge import index
from app.modules.knowledge.tests.synthetic_corpus import write_corpus

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = json.loads((ROOT / "fixtures/golden_case_001/golden_case.json").read_text(encoding="utf-8"))

# 劇本的每一步現在怎麼跑：(模組, 方式, 說明)。方式：API（真的網址）、共用介面、替身、略過
HOW = {
    1: ("M1", "API", "報修者呼叫 POST /api/v1/cases 建立案件（M1 第 8 步已接上資料庫）"),
    2: ("M1", "API", "報修者照追問一題一題回答 POST /api/v1/cases/{case_id}/intake/messages，"
                     "再確認草稿 POST /api/v1/cases/{case_id}/intake/submit"),
    3: ("M2", "API", "報修者上傳 inputs/m2_panel_alarm_E23.png（asset_id 帶 RTU-02，只當關聯資料）→ 辨識 → "
                     "對照原圖人工確認（辨識結果跟劇本不同就修正）；照片和覆核都寫進共用資料庫（M2 第 8 步，#85）"),
    4: ("M3", "API", "主管把 Golden Case 的感測片段 inputs/m3_sensor_fragment_oa_damper_stuck.json "
                     "送給 POST /api/v1/cases/{case_id}/fault-analyses"),
    5: ("M4", "API", "主管呼叫 POST /api/v1/cases/{case_id}/knowledge-queries（規則版：全文檢索前 5 段原文）；"
                     "自動檢查上沒有手冊 PDF，這個測試先用 M4 的合成迷你手冊建索引"),
    6: ("M5", "API", "主管用 M1 報修、M2 照片、M3 分析、M4 回答四筆紀錄產生決策建議（規則版；照片只用人工確認過的值），"
                     "再照建議建立工單草稿"),
    7: ("M5", "API", "主管核准"),
    8: ("M5", "API", "指派、技師開始作業、填完工回報送驗"),
    9: ("M5", "API", "主管驗證結案；整合頁看得到完整時間線"),
}

# 步驟 2 的回答（golden_case.json 用中文標題）對應 M1 追問的欄位（next_question_field）
ANSWER_LABELS = {"site_code": "地點", "asset_id": "設備", "symptom_summary": "症狀", "observed_at": "什麼時候開始",
                 "impact_level": "影響", "safety_concern": "安全"}

COMPLETION = {"work_summary": "調整外氣風門致動器連桿並測試開關", "checklist_results": [{"item": "隔離電源後才施工", "passed": True}],
              "attachments": [], "technician_note": "風門可以正常開到 100%"}


@pytest.fixture(autouse=True)
def clean_start(use_test_database, monkeypatch, tmp_path):
    """每個測試都從空的測試資料庫開始，再跟正式 Mac 一樣放入展示資料（db/seed.sql：地點、設備名冊）。
    M2 的原圖存到暫存資料夾，不寫進真的 runtime/evidence/。"""
    db.seed(use_test_database)
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")


def step(number):
    return next(item for item in GOLDEN["steps"] if item["step"] == number)


def login(account_id):
    browser = TestClient(app)
    assert browser.post("/api/v1/demo/session", json={"account_id": account_id}).status_code == 200
    return browser


def key():
    return {"Idempotency-Key": str(uuid4())}


def intake_message(text, number):
    """docs/01 第 5.2 節格式的一則報修訊息（報修者 A 從內部頁面送出）。"""
    return {"schema_version": "1.0", "message_id": f"golden-msg-{number:02d}", "reporter_id": "reporter_a",
            "text": text, "sent_at": "2026-10-10T09:00:00+08:00", "channel": "internal_web"}


def golden_sensor_fragment():
    """Golden Case 步驟 4 的感測片段：LBNL 外氣風門卡在全開的 2 小時資料（M3 validation，可直接送給 M3 的 API）。"""
    path = ROOT / "fixtures/golden_case_001" / step(4)["input"]["sensor_fragment"]
    return json.loads(path.read_text(encoding="utf-8"))


def test_every_golden_case_step_is_covered():
    """劇本的 9 個步驟在這裡都有寫現在怎麼跑，模組也對得上。"""
    assert {item["step"]: item["module"] for item in GOLDEN["steps"]} == {number: how[0] for number, how in HOW.items()}


def test_golden_case_walks_to_closed(tmp_path):
    """同一個 case_id 照劇本的狀態順序走到結案；M1 和 M5 的紀錄在同一條稽核鏈上；整合頁看得到。"""
    expected_fields = step(2)["expected"]["fields"]

    # 步驟 1（API）：報修者建立案件，拿到 case_id、intake_id、case_code
    reporter = login("reporter_a")
    created = reporter.post("/api/v1/cases", headers=key())
    assert created.status_code == 201, created.text
    case_id, intake_id = created.json()["data"]["case_id"], created.json()["data"]["intake_id"]
    assert UUID(case_id).version == 4 and UUID(intake_id).version == 4
    assert created.json()["data"]["case_state"] == "INTAKE_DRAFT"

    # 步驟 2（API）：照追問一題一題回答；已經講過的不再問，最後確認草稿送出分析
    golden_input = step(2)["input"]
    reply = reporter.post(f"/api/v1/cases/{case_id}/intake/messages",
                          json=intake_message(golden_input["first_message"], 1))
    assert reply.status_code == 200, reply.text
    asked = []
    while reply.json()["data"]["next_question_field"]:
        field = reply.json()["data"]["next_question_field"]
        assert field not in asked, f"{field} 已經回答過，不應該再問"
        asked.append(field)
        reply = reporter.post(f"/api/v1/cases/{case_id}/intake/messages",
                              json=intake_message(golden_input["answers_to_follow_up"][ANSWER_LABELS[field]],
                                                  len(asked) + 1))
        assert reply.status_code == 200, reply.text
    assert "symptom_summary" not in asked, "症狀第一句就講了，不用再問"
    fields = reply.json()["data"]["fields"]
    assert {name: fields[name] for name in ("site_code", "asset_id", "impact_level", "safety_concern")} == {
        name: expected_fields[name] for name in ("site_code", "asset_id", "impact_level", "safety_concern")}
    assert (fields["observed_at"] is None) == expected_fields["observed_at_unknown"]
    assert any(mention in fields["symptom_summary"] for mention in step(2)["expected"]["symptom_mentions"])

    submitted = reporter.post(f"/api/v1/cases/{case_id}/intake/submit", headers=key(), json={"confirmed": True})
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["data"]["case_state"] == "PENDING_ANALYSIS"
    with db.connect() as conn:   # M5 用 intake_id 讀共用的 case_inputs
        saved = conn.execute("SELECT data FROM case_inputs WHERE case_input_id = %s AND case_id = %s",
                             (intake_id, case_id)).fetchone()
    assert saved and saved[0]["site_code"] == expected_fields["site_code"]

    # 步驟 3（API）：報修者上傳面板照片 → 辨識 → 對照原圖人工確認；M5 只用人工確認過的值
    expected_photo = step(3)["expected"]
    image = ROOT / "fixtures/golden_case_001" / step(3)["input"]["image"]
    uploaded = reporter.post(f"/api/v1/cases/{case_id}/evidence/images", headers=key(),
                             files={"file": (image.name, image.read_bytes(), "image/png")},
                             data={"asset_id": expected_photo["asset_id"]})
    assert uploaded.status_code == 201, uploaded.text
    evidence_id = uploaded.json()["data"]["evidence_id"]
    assert uploaded.json()["data"]["asset_id"] == expected_photo["asset_id"], "設備是上傳時帶的關聯資料，不是辨識出來的"
    recognized = reporter.post(f"/api/v1/evidence/{evidence_id}/ocr", headers=key())
    assert recognized.status_code == 200, recognized.text
    ocr = recognized.json()["data"]
    units = expected_photo["reading_units"]                     # 讀數連單位一起比（閔暄 10/16，#105）
    want = {"alarm_code": expected_photo["alarm_code"],
            "readings": sorted((name, value, units[name]) for name, value in expected_photo["readings"].items())}
    got = {"alarm_code": ocr["alarm_code"],
           "readings": sorted((item["name"], item["value"], item.get("unit")) for item in ocr["readings"])}
    # 辨識結果跟劇本一樣就確認；不一樣（例如自動檢查的 Tesseract 版本不同）就照原圖修正：這裡測的是流程，辨識準確率看 M2 的評估
    review = {"reviewer_id": "reporter_a", "reason": "對照原圖確認警報碼和讀數", "decision": "confirm"}
    if got != want:
        review = {"reviewer_id": "reporter_a", "reason": "對照原圖修正", "decision": "correct",
                  "corrections": {"alarm_code": expected_photo["alarm_code"],
                                  "readings": [{"name": name, "value": value, "unit": units[name]}
                                               for name, value in expected_photo["readings"].items()]}}
    reviewed = reporter.patch(f"/api/v1/evidence/{evidence_id}/review", headers=key(), json=review)
    assert reviewed.status_code == 200, reviewed.text
    photo = reporter.get(f"/api/v1/evidence/{evidence_id}").json()
    assert (photo["data"]["value_source"], photo["needs_human_review"]) == ("human_review", False)
    assert photo["data"]["reviewed_result"]["alarm_code"] == expected_photo["alarm_code"]

    # 步驟 4（API）：M3 故障分析，只有主管可以執行
    supervisor, technician = login("supervisor_a"), login("technician_a")
    analysis = supervisor.post(f"/api/v1/cases/{case_id}/fault-analyses", headers=key(), json=golden_sensor_fragment())
    assert analysis.status_code == 201, analysis.text
    assert (analysis.json()["case_id"], analysis.json()["data"]["label"]) == (case_id, step(4)["expected"]["label"])

    # 步驟 5（API）：M4 查手冊（規則版），主管查；自動檢查上沒有手冊 PDF，先用合成迷你手冊建索引
    index.build_index("golden_case", *write_corpus(tmp_path / "m4_corpus"))
    knowledge = supervisor.post(f"/api/v1/cases/{case_id}/knowledge-queries", headers=key(),
                                json={"query": step(5)["input"]["question"]})
    assert knowledge.status_code == 201, knowledge.text
    assert (knowledge.json()["case_id"], knowledge.json()["data"]["answer_status"]) == (
        case_id, step(5)["expected"]["answer_status"])

    # 步驟 6（API）：M5 用 M1～M4 四筆紀錄產生決策建議（規則版），照建議建立工單草稿；草稿引用的就是這四筆
    records = {"intake_id": intake_id, "evidence_ids": [evidence_id],
               "fault_analysis_id": analysis.json()["data"]["fault_analysis_id"],
               "knowledge_answer_id": knowledge.json()["data"]["knowledge_answer_id"]}
    suggestion = supervisor.post(f"/api/v1/cases/{case_id}/decision-suggestions",
                                 json={**records, "method": "rule_baseline"})
    assert suggestion.status_code == 200, suggestion.text
    suggested = suggestion.json()["data"]
    assert f"照片辨識：警報 {expected_photo['alarm_code']}" in suggested["description"], "M5 要用人工確認過的照片結果"
    assert "evidence_unreviewed" not in suggested["warning_codes"]
    draft = supervisor.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key(),
                            json={"decision_suggestion_id": suggested["decision_suggestion_id"],
                                  "title": suggested["suggested_title"], "priority": suggested["suggested_priority"],
                                  "description": suggested["description"], "recommended_actions": suggested["suggested_actions"],
                                  "safety_notes": suggested["safety_notes"]})
    assert draft.status_code == 201, draft.text
    # 照建議原樣建草稿：照片的有效值、安全提醒都要存進工單，沒有欄位被改掉（組長 10/12：原本漏傳，存成空白）
    saved = draft.json()["data"]
    assert f"照片辨識：警報 {expected_photo['alarm_code']}" in saved["description"]
    assert saved["safety_notes"] and saved["safety_notes"] == suggested["safety_notes"]
    assert saved["origin"]["changed_fields"] == []
    cited = {ref["record_type"]: ref["id"] for ref in draft.json()["evidence"]}
    assert cited == {"intake": intake_id, "evidence": evidence_id, "fault_analysis": records["fault_analysis_id"],
                     "knowledge_answer": records["knowledge_answer_id"]}

    # 步驟 7～9（API）：核准、指派、作業、送驗、結案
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
    assert {module for module, _ in events} >= {"intake", "evidence_ocr", "work_order_decision"}
    assert audit.verify_chain([event for _, event in events])
    with db.connect() as conn:   # 結案後工單上的說明、安全提醒還在
        closed = conn.execute("SELECT data FROM work_orders WHERE work_order_id = %s", (work_order_id,)).fetchone()[0]
    assert f"照片辨識：警報 {expected_photo['alarm_code']}" in closed["description"] and closed["safety_notes"]
    page = supervisor.get(f"/demo/cases/{case_id}")
    assert page.status_code == 200 and case_id in page.text
    assert f"報修資料 <code>{intake_id[:8]}</code>" in page.text, "整合頁的 M1 區塊要顯示這個案件的報修資料"


def test_photo_recapture_request_reaches_m5():
    """
    真的 M2 API：上傳 → 辨識 → 主管要求重拍；M5 的建議要寫「要重拍」（不是「沒有人工確認」），不採用照片上的值。
    （組長 10/12：原本 view 的品質狀態只看機器判讀，人工要求重拍沒有交接到 M5）
    """
    from app.modules.work_order.tests.conftest import m1_intake, m3_analysis, m4_answer

    reporter, supervisor = login("reporter_a"), login("supervisor_a")
    case_id = reporter.post("/api/v1/cases", headers=key()).json()["data"]["case_id"]
    image = ROOT / "fixtures/golden_case_001" / step(3)["input"]["image"]
    uploaded = reporter.post(f"/api/v1/cases/{case_id}/evidence/images", headers=key(),
                             files={"file": (image.name, image.read_bytes(), "image/png")})
    evidence_id = uploaded.json()["data"]["evidence_id"]
    assert reporter.post(f"/api/v1/evidence/{evidence_id}/ocr", headers=key()).status_code == 200
    asked = supervisor.patch(f"/api/v1/evidence/{evidence_id}/review", headers=key(),
                             json={"reviewer_id": "supervisor_a", "decision": "request_recapture", "reason": "反光，請重拍"})
    assert asked.status_code == 200, asked.text
    suggestion = supervisor.post(f"/api/v1/cases/{case_id}/decision-suggestions",
                                 json={"intake_id": m1_intake(case_id), "evidence_ids": [evidence_id],
                                       "fault_analysis_id": m3_analysis(case_id), "knowledge_answer_id": m4_answer(case_id),
                                       "method": "rule_baseline"})
    assert suggestion.status_code == 200, suggestion.text
    data = suggestion.json()["data"]
    assert "evidence_recapture" in data["warning_codes"] and "evidence_unreviewed" not in data["warning_codes"]
    assert "1 張要重拍，沒有採用" in data["description"]
    assert ("evidence", evidence_id, "evidence-v2") in {(ref["record_type"], ref["id"], ref["version"])
                                                       for ref in suggestion.json()["evidence"]}


def golden_intake(reporter):
    """照 Golden Case 步驟 1～2 建立案件、回答追問、送出分析（真的 M1 API）。回傳 (case_id, intake_id)。"""
    created = reporter.post("/api/v1/cases", headers=key()).json()["data"]
    case_id, answers = created["case_id"], step(2)["input"]
    reply = reporter.post(f"/api/v1/cases/{case_id}/intake/messages", json=intake_message(answers["first_message"], 1))
    number = 1
    while reply.json()["data"]["next_question_field"]:
        number += 1
        label = ANSWER_LABELS[reply.json()["data"]["next_question_field"]]
        reply = reporter.post(f"/api/v1/cases/{case_id}/intake/messages",
                              json=intake_message(answers["answers_to_follow_up"][label], number))
    assert reporter.post(f"/api/v1/cases/{case_id}/intake/submit", headers=key(), json={"confirmed": True}).status_code == 200
    return case_id, created["intake_id"]


def new_suggestion(supervisor, case_id, records):
    """主管用這些紀錄產生決策建議（規則版）。"""
    suggestion = supervisor.post(f"/api/v1/cases/{case_id}/decision-suggestions",
                                 json={**records, "method": "rule_baseline"})
    assert suggestion.status_code == 200, suggestion.text
    return suggestion


def draft_from(supervisor, case_id, suggestion):
    """照建議原樣建立（或重建）工單草稿。"""
    suggested = suggestion.json()["data"]
    return supervisor.post(f"/api/v1/cases/{case_id}/work-order-drafts", headers=key(),
                           json={"decision_suggestion_id": suggested["decision_suggestion_id"],
                                 "title": suggested["suggested_title"], "priority": suggested["suggested_priority"],
                                 "description": suggested["description"], "recommended_actions": suggested["suggested_actions"],
                                 "safety_notes": suggested["safety_notes"]})


def act(browser, work_order, action, **fields):
    return browser.post(f"/api/v1/work-orders/{work_order['work_order_id']}/actions", headers=key(),
                        json={"action": action, "expected_version": work_order["version"], **fields})


def versions(refs, record_type):
    """引用清單裡這種紀錄的版本（照順序）。"""
    return [ref["version"] for ref in refs if ref["record_type"] == record_type]


def resupply_and_resubmit(reporter, case_id):
    """報修者補交一則訊息（NEEDS_INFORMATION → INTAKE_DRAFT），再送出（→ PENDING_ANALYSIS，報修資料版本加一）。"""
    supplied = reporter.post(f"/api/v1/cases/{case_id}/intake/messages", json=intake_message("面板照片已經重新確認", 20))
    assert supplied.status_code == 200, supplied.text
    resubmitted = reporter.post(f"/api/v1/cases/{case_id}/intake/submit", headers=key(), json={"confirmed": True})
    assert resubmitted.status_code == 200, resubmitted.text
    assert resubmitted.json()["data"]["case_state"] == "PENDING_ANALYSIS"


def test_photo_rechecked_after_the_draft_can_be_approved_after_a_redraft():
    """
    真的 M1、M2、M5 API：照片確認後建草稿 → 同一張照片重新辨識、人工修正 → 舊草稿核准要擋（409）
    → 主管退回補件 → 報修者補交、再送出 → 重新產生建議、重建同一張工單 → 可以核准；舊的照片版本留在證據引用和草稿歷史。
    （組長 10/12 複查 #86：原本重建草稿時新的照片版本被丟掉，合法的恢復流程也一直不能核准）
    """
    from app.modules.work_order.tests.conftest import m3_analysis, m4_answer

    reporter, supervisor = login("reporter_a"), login("supervisor_a")
    case_id, intake_id = golden_intake(reporter)
    image = ROOT / "fixtures/golden_case_001" / step(3)["input"]["image"]
    uploaded = reporter.post(f"/api/v1/cases/{case_id}/evidence/images", headers=key(),
                             files={"file": (image.name, image.read_bytes(), "image/png")})
    evidence_id = uploaded.json()["data"]["evidence_id"]
    assert reporter.post(f"/api/v1/evidence/{evidence_id}/ocr", headers=key()).status_code == 200
    confirmed = reporter.patch(f"/api/v1/evidence/{evidence_id}/review", headers=key(),
                               json={"reviewer_id": "reporter_a", "decision": "confirm", "reason": "對照原圖確認"})
    assert confirmed.status_code == 200, confirmed.text
    records = {"intake_id": intake_id, "evidence_ids": [evidence_id], "fault_analysis_id": m3_analysis(case_id),
               "knowledge_answer_id": m4_answer(case_id)}

    first = new_suggestion(supervisor, case_id, records)
    [old_version] = versions(first.json()["evidence"], "evidence")
    draft = draft_from(supervisor, case_id, first)
    assert draft.status_code == 201, draft.text
    old = draft.json()["data"]

    # 同一張照片重新辨識、人工修正（修訂版號再加兩次）：舊草稿用的照片版本過期，核准要擋
    assert reporter.post(f"/api/v1/evidence/{evidence_id}/ocr", headers=key()).status_code == 200
    corrected = reporter.patch(f"/api/v1/evidence/{evidence_id}/review", headers=key(), json={
        "reviewer_id": "reporter_a", "decision": "correct", "reason": "對照原圖修正",
        "corrections": {"alarm_code": "E23", "readings": [{"name": "SAT", "value": 13.9, "unit": "C"}]}})
    assert corrected.status_code == 200, corrected.text
    refused = act(supervisor, old, "approve")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "EVIDENCE_OUTDATED", refused.text

    # 退回補件 → 報修者補交、再送出（M1）→ 重新產生建議、重建同一張工單
    assert act(supervisor, old, "request_more_information", note="照片重新辨識過，請補交後重新產生建議").status_code == 200
    resupply_and_resubmit(reporter, case_id)
    second = new_suggestion(supervisor, case_id, records)
    [new_version] = versions(second.json()["evidence"], "evidence")
    assert new_version != old_version
    redraft = draft_from(supervisor, case_id, second)
    assert redraft.status_code == 200, redraft.text
    data = redraft.json()["data"]
    assert data["work_order_id"] == old["work_order_id"]
    assert versions(data["current_evidence_refs"], "evidence") == [new_version]
    assert versions(redraft.json()["evidence"], "evidence") == [old_version, new_version]
    assert versions(data["draft_history"][-1]["current_evidence_refs"], "evidence") == [old_version]

    approved = act(supervisor, data, "approve", note="照片重新確認過")
    assert approved.status_code == 200, approved.text
    assert approved.json()["data"]["case_state"] == "APPROVED"


def test_old_suggestion_is_refused_after_the_reporter_resubmits():
    """
    真的 M1、M5 API：建草稿 → 主管退回補件 → 報修者補交、再送出（報修資料 intake-v1 → v2）
    → 拿補交前的舊建議重建要擋（409 INTAKE_OUTDATED，狀態不變、留安全紀錄）
    → 重新產生建議、重建同一張工單 → 可以核准；舊的報修資料版本留在證據引用和草稿歷史。
    （組長 10/12 複查 #86：報修資料也要比對版本）
    """
    from app.modules.work_order.tests.conftest import m3_analysis, m4_answer

    reporter, supervisor = login("reporter_a"), login("supervisor_a")
    case_id, intake_id = golden_intake(reporter)
    records = {"intake_id": intake_id, "fault_analysis_id": m3_analysis(case_id), "knowledge_answer_id": m4_answer(case_id)}
    old_suggestion = new_suggestion(supervisor, case_id, records)
    assert versions(old_suggestion.json()["evidence"], "intake") == ["intake-v1"]
    draft = draft_from(supervisor, case_id, old_suggestion)
    assert draft.status_code == 201, draft.text
    old = draft.json()["data"]

    assert act(supervisor, old, "request_more_information", note="請補充面板照片").status_code == 200
    resupply_and_resubmit(reporter, case_id)
    refused = draft_from(supervisor, case_id, old_suggestion)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "INTAKE_OUTDATED" and "報修資料" in refused.json()["error"]["message"]
    with db.connect() as conn:
        assert conn.execute("SELECT state FROM cases WHERE case_id = %s", (case_id,)).fetchone()[0] == "PENDING_ANALYSIS"
    last = audit.list_for_case(case_id)[-1]
    assert (last["action"], last["attempted_action"], last["reason"]) == ("security_rejection", "create_draft", "INTAKE_OUTDATED")

    redraft = draft_from(supervisor, case_id, new_suggestion(supervisor, case_id, records))
    assert redraft.status_code == 200, redraft.text
    data = redraft.json()["data"]
    assert data["work_order_id"] == old["work_order_id"]
    assert versions(data["current_evidence_refs"], "intake") == ["intake-v2"]
    assert versions(redraft.json()["evidence"], "intake") == ["intake-v1", "intake-v2"]
    assert versions(data["draft_history"][-1]["current_evidence_refs"], "intake") == ["intake-v1"]
    approved = act(supervisor, data, "approve", note="報修資料補齊了")
    assert approved.status_code == 200, approved.text
    assert approved.json()["data"]["case_state"] == "APPROVED"


def test_manual_screen_reread_then_supervisor_review_reaches_m5():
    """
    真的 M1、M2、M5 API（組長 10/13：M2 流程走通）：報修 → 上傳照片 → 自動辨識 → 人工框選螢幕重新辨識 → 主管覆核
    → M5 只用主管確認過的、人工框選那一次的結果 → 建草稿 → 核准。
    自動辨識的那一次照樣留著（不覆蓋）；M5 引用的是覆核後的照片版本。
    （人工框選用自動找到的螢幕範圍當使用者點的四個角；照片是 Golden Case 的面板圖）
    """
    from app.modules.work_order import upstream
    from app.modules.work_order.tests.conftest import m3_analysis, m4_answer

    expected = step(3)["expected"]
    reporter, supervisor = login("reporter_a"), login("supervisor_a")
    case_id, intake_id = golden_intake(reporter)
    image = ROOT / "fixtures/golden_case_001" / step(3)["input"]["image"]
    uploaded = reporter.post(f"/api/v1/cases/{case_id}/evidence/images", headers=key(),
                             files={"file": (image.name, image.read_bytes(), "image/png")},
                             data={"asset_id": expected["asset_id"]})
    assert uploaded.status_code == 201, uploaded.text
    evidence_id = uploaded.json()["data"]["evidence_id"]

    # 自動辨識 → 使用者在照片上點出螢幕四個角，重新辨識（這次不自動找螢幕）
    automatic = reporter.post(f"/api/v1/evidence/{evidence_id}/ocr", headers=key())
    assert automatic.status_code == 200, automatic.text
    assert automatic.json()["data"]["screen_source"] == "auto"
    corners = automatic.json()["data"]["screen_region"]
    framed = reporter.post(f"/api/v1/evidence/{evidence_id}/ocr", headers=key(), json={"screen_region": corners})
    assert framed.status_code == 200, framed.text
    framed_data = framed.json()["data"]
    assert framed_data["screen_source"] == "manual" and "screen-manual" in framed.json()["model_version"]
    assert framed_data["quality_status"] == "readable"
    with db.connect() as conn:   # 每次辨識都留一筆，不蓋掉前一次
        assert conn.execute("SELECT count(*) FROM ocr_results WHERE evidence_id = %s", (evidence_id,)).fetchone()[0] == 2

    # 主管對照原圖覆核：讀到的跟劇本一樣就確認，不一樣就修正（這裡測流程，準確率看 M2 的評估）
    want = {"alarm_code": expected["alarm_code"], "readings": sorted(expected["readings"].items())}
    got = {"alarm_code": framed_data["alarm_code"],
           "readings": sorted((item["name"], item["value"]) for item in framed_data["readings"])}
    review = {"reviewer_id": "supervisor_a", "reason": "對照原圖確認人工框選後的結果", "decision": "confirm"}
    if got != want:
        units = {"SAT": "C", "RAT": "C", "OAD": "%"}
        review = {"reviewer_id": "supervisor_a", "reason": "對照原圖修正", "decision": "correct",
                  "corrections": {"alarm_code": expected["alarm_code"],
                                  "readings": [{"name": name, "value": value, "unit": units[name]}
                                               for name, value in expected["readings"].items()]}}
    reviewed = supervisor.patch(f"/api/v1/evidence/{evidence_id}/review", headers=key(), json=review)
    assert reviewed.status_code == 200, reviewed.text

    # M5 讀到的是人工框選那一次、主管確認過的有效值
    photo = upstream.get("evidence", evidence_id, case_id)
    assert "screen-manual" in photo["data"]["model_version"]
    assert (photo["data"]["value_source"], photo["data"]["needs_human_review"]) == ("human_review", False)
    assert photo["data"]["effective_result"]["alarm_code"] == expected["alarm_code"]
    records = {"intake_id": intake_id, "evidence_ids": [evidence_id], "fault_analysis_id": m3_analysis(case_id),
               "knowledge_answer_id": m4_answer(case_id)}
    suggestion = new_suggestion(supervisor, case_id, records)
    description = suggestion.json()["data"]["description"]
    assert f"照片辨識：警報 {expected['alarm_code']}" in description and "（人工確認過）" in description
    assert versions(suggestion.json()["evidence"], "evidence") == [photo["version"]]
    draft = draft_from(supervisor, case_id, suggestion)
    assert draft.status_code == 201, draft.text
    approved = act(supervisor, draft.json()["data"], "approve", note="照片已人工框選、主管確認")
    assert approved.status_code == 200 and approved.json()["data"]["case_state"] == "APPROVED", approved.text

    events = audit.list_with_module(case_id)
    assert {module for module, _ in events} >= {"intake", "evidence_ocr", "work_order_decision"}
    assert audit.verify_chain([event for _, event in events])
