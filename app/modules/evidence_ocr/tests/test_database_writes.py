"""
M2 第 8 步：照片和辨識結果寫進共用資料庫（組長 10/10；docs/02 第 4.2、5.5、10 節，docs/06 第 3、6 節）。

M3、M4、M5 引用照片時去共用的 evidence 表查，查不到就回 404；所以上傳要寫 evidence、辨識要寫 ocr_results，
每一步都寫稽核紀錄（audit_logs）。原圖檔案照樣存在 runtime/evidence/（大型檔案存檔案，資料庫存位置和雜湊）。
模型的原始結果寫進 ocr_results.data 之後不改；人工覆核只更新 review_status，細節另外存（第一階段先留在 record.json）。

用真的測試資料庫（use_test_database）；本機沒開資料庫時跳過，GitHub 的自動檢查一定會跑。

    pytest app/modules/evidence_ocr/tests/test_database_writes.py -q
"""

import hashlib
from uuid import uuid4

import psycopg
import pytest

from app.common import audit, db
from app.common.auth import DEMO_ACCOUNTS
from app.common.cases import get_case_view
from app.modules.evidence_ocr import evidence_store, ocr_engine, router
from app.modules.evidence_ocr.tests.m2_images import png_bytes
from app.modules.evidence_ocr.tests.test_access_database import new_case
from app.modules.evidence_ocr.tests.test_evidence_flow import fake_tesseract
from app.modules.evidence_ocr.tests.test_router import assert_error, login
from app.modules.fault_analysis import store as fault_analysis_store


@pytest.fixture(autouse=True)
def database(use_test_database, tmp_path, monkeypatch):
    """全新的測試資料庫；上傳的圖存到暫存資料夾；OCR 用固定結果的假引擎（讀到 E07、SAT 12.4）。"""
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(ocr_engine, "run_tesseract", fake_tesseract)
    monkeypatch.setattr(router, "OCR_METHOD", "baseline")


def upload(browser, case_id):
    response = browser.post(f"/api/v1/cases/{case_id}/evidence/images",
                            files={"file": ("panel.png", png_bytes(), "image/png")})
    assert response.status_code == 201, response.text
    return response.json()["data"]["evidence_id"]


def rows(query, *params):
    with db.connect() as conn:
        return conn.execute(query, params).fetchall()


def audit_actions(case_id):
    return [event["action"] for event in audit.list_for_case(case_id)]


# ---------- 上傳 → evidence ----------

def test_upload_writes_evidence_row():
    case_id = new_case()
    evidence_id = upload(login("reporter_a"), case_id)
    found = rows("SELECT case_id::text, file_path, sha256, content_type, created_by FROM evidence "
                 "WHERE evidence_id = %s", evidence_id)
    assert len(found) == 1, "上傳後共用的 evidence 表要有這一筆"
    case_in_row, file_path, sha256, content_type, created_by = found[0]
    assert (case_in_row, content_type, created_by) == (case_id, "image/png", "reporter_a")
    assert sha256 == hashlib.sha256(png_bytes()).hexdigest()
    record = evidence_store.load_record(evidence_id)
    assert file_path == record["file_path"], "資料庫記的位置就是原圖存放的位置"
    assert evidence_store.image_path(record).read_bytes() == png_bytes(), "原圖照樣存成檔案，一個位元組都不改"


def test_other_modules_find_uploaded_evidence():
    """M3（M4 同一種查法）用 case_id + evidence_id 查共用的 evidence 表：同一個案件查得到，別的案件查不到。"""
    case_id, other_case = new_case(), new_case()
    evidence_id = upload(login("reporter_a"), case_id)
    assert fault_analysis_store.evidence_belongs_to_case(case_id, [evidence_id])
    assert not fault_analysis_store.evidence_belongs_to_case(other_case, [evidence_id])


def test_case_view_lists_uploaded_evidence():
    """整合頁（共用的案件完整視圖）看得到這張照片；不透露檔案位置。"""
    case_id = new_case()
    evidence_id = upload(login("reporter_a"), case_id)
    view = get_case_view(case_id, DEMO_ACCOUNTS["supervisor_a"])
    assert [item["evidence_id"] for item in view["evidence"]] == [evidence_id]
    assert "file_path" not in view["evidence"][0]


def test_upload_keeps_nothing_when_database_write_fails(monkeypatch):
    """
    寫資料庫失敗（這裡讓稽核紀錄寫不進去）：整筆不算——沒有 evidence 列、原圖資料夾刪掉、回 503 可以重試。
    使用者拿到 evidence_id 時，原圖和資料庫紀錄一定都在（docs/02 第 10 節：不丟失原圖與 evidence_id）。
    """
    case_id = new_case()

    def broken(*_args, **_kwargs):
        raise psycopg.OperationalError("資料庫斷線（測試）")

    monkeypatch.setattr(audit, "append", broken)
    response = login("reporter_a").post(f"/api/v1/cases/{case_id}/evidence/images",
                                        files={"file": ("panel.png", png_bytes(), "image/png")})
    envelope = assert_error(response, 503, "EVIDENCE_SAVE_FAILED")
    assert envelope.error.retryable is True
    assert rows("SELECT 1 FROM evidence WHERE case_id = %s", case_id) == []
    assert evidence_store.list_case_records(case_id) == [], "沒存進資料庫的照片，檔案也不留"


# ---------- 辨識 → ocr_results ----------

def test_ocr_writes_ocr_results_row_and_keeps_earlier_runs():
    case_id = new_case()
    reporter = login("reporter_a")
    evidence_id = upload(reporter, case_id)
    first = reporter.post(f"/api/v1/evidence/{evidence_id}/ocr")
    assert first.status_code == 200, first.text
    found = rows("SELECT case_id::text, model_version, review_status, data FROM ocr_results "
                 "WHERE evidence_id = %s", evidence_id)
    assert len(found) == 1, "辨識後共用的 ocr_results 表要有一筆"
    case_in_row, model_version, review_status, data = found[0]
    assert (case_in_row, model_version, review_status) == (case_id, first.json()["model_version"], "unreviewed")
    assert data["alarm_code"] == "E07" and data["readings"] == first.json()["data"]["readings"]

    assert reporter.post(f"/api/v1/evidence/{evidence_id}/ocr").status_code == 200
    again = rows("SELECT data FROM ocr_results WHERE evidence_id = %s ORDER BY created_at", evidence_id)
    assert len(again) == 2, "重新辨識是新的一筆，不覆蓋"
    assert again[0][0] == data, "第一次的模型結果不變"


def test_ocr_engine_failure_keeps_evidence_and_writes_no_result(monkeypatch):
    """OCR 引擎壞掉：回 503 可以重試；evidence 和原圖都在，不寫半筆辨識結果（docs/02 第 10 節）。"""
    case_id = new_case()
    reporter = login("reporter_a")
    evidence_id = upload(reporter, case_id)

    def broken(_pixels):
        raise ocr_engine.OcrEngineError("OCR_ENGINE_UNAVAILABLE", "OCR 引擎沒有回應（測試）")

    monkeypatch.setattr(ocr_engine, "run_tesseract", broken)
    assert reporter.post(f"/api/v1/evidence/{evidence_id}/ocr").status_code == 503
    assert rows("SELECT 1 FROM ocr_results WHERE evidence_id = %s", evidence_id) == []
    assert len(rows("SELECT 1 FROM evidence WHERE evidence_id = %s", evidence_id)) == 1


# ---------- 覆核 → 只更新 review_status，模型結果不動 ----------

def review(browser, evidence_id, key=None, **body):
    headers = {"Idempotency-Key": key} if key else {}
    return browser.patch(f"/api/v1/evidence/{evidence_id}/review", headers=headers,
                         json={"reviewer_id": "supervisor_a", "reason": "對照原圖", **body})


def test_review_updates_status_but_not_model_result():
    case_id = new_case()
    supervisor = login("supervisor_a")
    evidence_id = upload(supervisor, case_id)
    assert supervisor.post(f"/api/v1/evidence/{evidence_id}/ocr").status_code == 200
    (model_data,), = rows("SELECT data FROM ocr_results WHERE evidence_id = %s", evidence_id)

    response = review(supervisor, evidence_id, decision="correct", corrections={"alarm_code": "E08"})
    assert response.status_code == 200, response.text
    (status, data_after), = rows("SELECT review_status, data FROM ocr_results WHERE evidence_id = %s", evidence_id)
    assert status == "corrected", "覆核狀態要更新到資料庫，後續模組才知道這筆被人改過"
    assert data_after == model_data, "模型的原始結果不能被人工值蓋掉（docs/02 第 5.5 節）"


def test_review_resend_with_same_key_writes_one_audit_event():
    case_id = new_case()
    supervisor = login("supervisor_a")
    evidence_id = upload(supervisor, case_id)
    assert supervisor.post(f"/api/v1/evidence/{evidence_id}/ocr").status_code == 200
    key = str(uuid4())
    for _ in range(2):
        assert review(supervisor, evidence_id, key=key, decision="confirm").status_code == 200
    assert audit_actions(case_id).count("evidence_review_confirm") == 1, "重送不重複寫稽核紀錄（docs/02 第 5.5 節）"


# ---------- 稽核紀錄 ----------

def test_upload_ocr_review_each_write_audit_event():
    case_id = new_case()
    supervisor = login("supervisor_a")
    evidence_id = upload(supervisor, case_id)
    assert supervisor.post(f"/api/v1/evidence/{evidence_id}/ocr").status_code == 200
    assert review(supervisor, evidence_id, decision="correct", corrections={"alarm_code": "E08"}).status_code == 200

    assert audit_actions(case_id) == ["evidence_upload", "evidence_ocr", "evidence_review_correct"]
    modules = {module for module, _event in audit.list_with_module(case_id)}
    assert modules == {"evidence_ocr"}
    assert audit.verify_chain(audit.list_for_case(case_id)), "跟其他模組串在同一條防竄改的鏈上"
