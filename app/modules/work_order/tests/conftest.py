"""
M5 測試共用的設定：測試一律不連真的模型（Ollama 有沒有開都一樣）。

- 預設：模型「不能用」，跟沒開 Ollama 一樣，系統會改用固定模板（fallback）。
- 要測 AI 版時，用 fake_model 決定假的模型回什麼：
      model = fake_model(agree)                        # 回一份合格的建議
      model = fake_model({"suggested_title": ...})     # 回指定的內容
      model = fake_model(llm.LLMUnavailable(...), agree)  # 第一次失敗、第二次成功
"""

import json
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from psycopg.types.json import Jsonb

from app.common import db, llm
from app.modules.work_order import agent, upstream


def agree(agent_input):
    """跟規則一致的合格建議：優先級用規則的下限、處置只用手冊支持的、三筆上游紀錄都引用。"""
    upstream = agent_input["upstream"]
    return {
        "suggested_priority": agent_input["minimum_priority"],
        "suggested_title": "AI：檢查 RTU 設備狀況",
        "suggested_actions": list(upstream["knowledge_answer"]["supported_actions"]),
        "safety_notes": ["依現場核准 SOP 隔離設備後再檢查"],
        "evidence_refs": [{"type": "record", "record_type": name, "id": record["id"], "version": record["version"]}
                          for name, record in upstream.items()],
        "warnings": [],
    }


class FakeModel:
    """假的模型：依序用 replies 回答（用完就一直用最後一個），並記住每次收到的輸入和上一次的問題。"""

    def __init__(self, *replies):
        self.replies = list(replies) or [agree]
        self.calls = []

    def __call__(self, agent_input, problems=None):
        self.calls.append({"input": agent_input, "problems": problems})
        reply = self.replies[min(len(self.calls), len(self.replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        data = reply(agent_input) if callable(reply) else reply
        return llm.LLMResult(data=data, raw_output=json.dumps(data, ensure_ascii=False), repaired=False,
                             model_version=llm.MODEL_VERSION, processing_ms=5)


@pytest.fixture(autouse=True)
def model_unavailable_by_default(monkeypatch):
    """預設模型不能用：測試不會去連真的 Ollama。"""
    monkeypatch.setattr(agent, "ask_model", FakeModel(llm.LLMUnavailable("測試不連真的模型", code="LLM_UNAVAILABLE")))


def own_record(case_id):
    """
    登記一筆屬於 case_id 的上游紀錄（M3 的故障分析），回傳引用它的 evidence ref。
    建立草稿、核准時，引用的紀錄要查得到而且屬於這個案件；同一個案件每次拿到同一筆，重送的請求內容才會一樣。
    """
    record_id = str(uuid5(NAMESPACE_URL, f"fault_analysis:{case_id}"))
    upstream.register("fault_analysis", record_id, case_id, {"label": "oa_damper_stuck"}, "rtu-fault-v1.0.0")
    return {"type": "record", "record_type": "fault_analysis", "id": record_id, "version": "rtu-fault-v1.0.0"}


@pytest.fixture
def fake_model(monkeypatch):
    """換成指定回答的假模型，回傳它（可以查它收到了什麼）。"""
    def install(*replies):
        model = FakeModel(*replies)
        monkeypatch.setattr(agent, "ask_model", model)
        return model
    return install


# ---------- 第 8 步：M1、M3、M4 自己寫進共用資料表的紀錄（不是登記的假紀錄） ----------

# M1 報修資料齊全時的樣子（docs/01 第 4.2 節）
INTAKE = {"site_code": "TPE-01", "asset_id": "RTU-03", "asset_description": None,
          "symptom_summary": "二樓辦公室很悶，出風口的風是熱的", "impact_level": "medium", "safety_concern": False}
M3_VERSION = "rtu-fault-rf-v1"
M4_INDEX = "rtu-kb-v2-8b27bab2"


def m1_intake(case_id):
    """M1 寫進 case_inputs 的報修紀錄，回傳 case_input_id。"""
    record_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO case_inputs (case_input_id, case_id, version, data) VALUES (%s, %s, 1, %s)",
                     (record_id, case_id, Jsonb(INTAKE)))
    return record_id


def m1_resubmit(intake_id):
    """M1 報修者補交、再送出：同一筆 case_inputs 的 version 加一、內容換新（跟 intake store 的 upsert_case_input 一樣）。"""
    with db.connect() as conn:
        conn.execute("UPDATE case_inputs SET version = version + 1, data = %s WHERE case_input_id = %s",
                     (Jsonb({**INTAKE, "symptom_summary": INTAKE["symptom_summary"] + "，補充：早上就開始了"}), intake_id))


def m3_analysis(case_id, label="oa_damper_stuck", confidence=0.87, low_confidence=False):
    """M3 寫進 fault_analyses 的故障分析（欄位跟 app/modules/fault_analysis/store.insert_analysis 一樣）。"""
    record_id = str(uuid4())
    record = {"fault_analysis_id": record_id, "case_id": case_id, "label": label, "confidence": confidence,
              "low_confidence": low_confidence, "model_version": M3_VERSION, "status": "success"}
    with db.connect() as conn:
        conn.execute("INSERT INTO fault_analyses (fault_analysis_id, case_id, label, confidence, low_confidence, "
                     "model_version, data) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                     (record_id, case_id, label, confidence, low_confidence, M3_VERSION, Jsonb(record)))
    return record_id


def m4_answer(case_id, answer_status="grounded"):
    """M4 寫進 knowledge_answers 的查手冊回答（欄位跟 app/modules/knowledge/store.py 一樣）。"""
    record_id = str(uuid4())
    grounded = answer_status == "grounded"
    with db.connect() as conn:
        conn.execute("INSERT INTO knowledge_answers (knowledge_answer_id, case_id, query, answer, answer_status, "
                     "refusal_reason, model_version, index_version, data) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                     (record_id, case_id, "外氣風門卡住時，依手冊要檢查哪些項目？",
                      "依核准文件，先比對風門命令與回授。" if grounded else None, answer_status,
                      None if grounded else "手冊沒有足夠依據", "rule-baseline-v1", M4_INDEX,
                      Jsonb({"method": "baseline", "evidence": []})))
    return record_id


# ---------- M2 的照片（view evidence_current 的 data，docs/02、#85） ----------

# 機器讀的值（模型原始結果）和人工確認的值（有效值）故意不一樣，測得出 M5 用的是哪一個
PHOTO_MODEL_RESULT = {"alarm_code": "E07", "readings": [{"name": "SAT", "value": 18.8, "unit": "C"}]}
PHOTO_REVIEWED_RESULT = {"alarm_code": "E23", "readings": [{"name": "SAT", "value": 13.9, "unit": "C"},
                                                           {"name": "OAD", "value": 100, "unit": "%"},
                                                           {"name": "RAT", "value": 20.2, "unit": "C"}]}


def photo_data(review="confirmed", quality="readable", effective=None, decision=None):
    """
    一張照片在 evidence_current 裡的 data：只有 confirmed／corrected 才有有效值（effective_result）。
    decision="request_recapture"：人工要求重拍（review_status 是 rejected），有效品質狀態變成 needs_recapture（migration 009）。
    """
    reviewed = review in ("confirmed", "corrected")
    return {"photo_kind": "device", "quality_status": quality, "review_status": review, "review_decision": decision,
            "effective_quality_status": "needs_recapture" if decision == "request_recapture" else quality,
            "model_result": PHOTO_MODEL_RESULT,
            "effective_result": (effective or PHOTO_REVIEWED_RESULT) if reviewed else None,
            "value_source": "human_review" if reviewed else "model", "needs_human_review": not reviewed}


def m2_photo(case_id, review=None, quality="readable", effective=None):
    """
    M2 寫進共用資料表的照片（欄位跟 app/modules/evidence_ocr/evidence_db.py 一樣）：上傳 → 辨識 → 人工覆核（可省略），
    每一步修訂版號加一。回傳 evidence_id。
    """
    evidence_id, ocr_id = str(uuid4()), str(uuid4())
    review_status = {"confirm": "confirmed", "correct": "corrected", "reject": "rejected",
                     "request_recapture": "rejected"}.get(review, "unreviewed")
    with db.connect() as conn:
        conn.execute("INSERT INTO evidence (evidence_id, case_id, file_path, sha256, content_type, created_by, metadata, "
                     "revision) VALUES (%s, %s, %s, %s, 'image/png', 'reporter_a', %s, %s)",
                     (evidence_id, case_id, f"runtime/evidence/{evidence_id}.png", uuid4().hex * 2,
                      Jsonb({"photo_kind": "device"}), 2 if review else 1))
        conn.execute("INSERT INTO ocr_results (ocr_result_id, evidence_id, case_id, model_version, review_status, data) "
                     "VALUES (%s, %s, %s, 'improved+test', %s, %s)",
                     (ocr_id, evidence_id, case_id, review_status, Jsonb({**PHOTO_MODEL_RESULT, "quality_status": quality})))
        if review:
            result = None if review in ("reject", "request_recapture") else (effective or PHOTO_REVIEWED_RESULT)
            details = {"quality_status": "needs_recapture" if review == "request_recapture" else quality}
            conn.execute("INSERT INTO ocr_reviews (review_id, ocr_result_id, evidence_id, case_id, decision, review_status, "
                         "reviewed_result, reason, reviewer_id, role, revision, data) "
                         "VALUES (%s, %s, %s, %s, %s, %s, %s, '測試', 'reporter_a', 'reporter', 2, %s)",
                         (str(uuid4()), ocr_id, evidence_id, case_id, review, review_status,
                          Jsonb(result) if result is not None else None, Jsonb(details)))
    return evidence_id


def m2_reread(evidence_id, case_id):
    """M2 重新辨識這張照片：多一筆 OCR 結果（還沒覆核），修訂版號加一（跟 evidence_db 一樣），之前的人工確認就不算了。"""
    with db.connect() as conn:
        conn.execute("UPDATE evidence SET revision = revision + 1 WHERE evidence_id = %s", (evidence_id,))
        conn.execute("INSERT INTO ocr_results (ocr_result_id, evidence_id, case_id, model_version, review_status, data, "
                     "created_at) VALUES (%s, %s, %s, 'improved+test', 'unreviewed', %s, now() + interval '1 second')",
                     (str(uuid4()), evidence_id, case_id, Jsonb({**PHOTO_MODEL_RESULT, "quality_status": "readable"})))


def m2_confirm_latest(evidence_id, case_id):
    """M2 人工確認這張照片最新的那次辨識：多一筆覆核、更新那次辨識的 review_status，修訂版號加一（跟 evidence_db 一樣）。"""
    with db.connect() as conn:
        ocr_id = conn.execute("SELECT ocr_result_id FROM ocr_results WHERE evidence_id = %s ORDER BY created_at DESC "
                              "LIMIT 1", (evidence_id,)).fetchone()[0]
        revision = conn.execute("UPDATE evidence SET revision = revision + 1 WHERE evidence_id = %s RETURNING revision",
                                (evidence_id,)).fetchone()[0]
        conn.execute("INSERT INTO ocr_reviews (review_id, ocr_result_id, evidence_id, case_id, decision, review_status, "
                     "reviewed_result, reason, reviewer_id, role, revision, data) "
                     "VALUES (%s, %s, %s, %s, 'confirm', 'confirmed', %s, '測試', 'reporter_a', 'reporter', %s, %s)",
                     (str(uuid4()), ocr_id, evidence_id, case_id, Jsonb(PHOTO_REVIEWED_RESULT), revision,
                      Jsonb({"quality_status": "readable"})))
        conn.execute("UPDATE ocr_results SET review_status = 'confirmed' WHERE ocr_result_id = %s", (ocr_id,))

