"""
M2 權限的測試（docs/06 第 3 節；組長 10/5 第 5～7 點）：上傳、辨識、覆核、查看分開，加上案件權限。

案件權限用 conftest.py 的假案件清單（規則跟共用的 cases.get_case_view 一樣），不需要資料庫。
真的接資料庫的版本在 test_access_database.py。

    pytest app/modules/evidence_ocr/tests/test_access.py -q
"""

import pytest


from app.modules.evidence_ocr import evidence_store, ocr_engine, router
from app.modules.evidence_ocr.tests.conftest import (
    CASE_ASSIGNED_TO_TECH_A,
    CASE_CLOSED,
    CASE_OF_REPORTER_A,
    CASE_OF_REPORTER_B,
    CASE_REJECTED,
)
from app.modules.evidence_ocr.tests.m2_images import png_bytes
from app.modules.evidence_ocr.tests.test_evidence_flow import fake_tesseract
from app.modules.evidence_ocr.tests.test_router import assert_error, login


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """上傳的圖存到暫存資料夾；OCR 換成假的（固定讀到 ALARM E07、SAT 12.4 C）。"""
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(ocr_engine, "run_tesseract", fake_tesseract)
    monkeypatch.setattr(router, "OCR_METHOD", "baseline")   # 這裡測流程，固定用 baseline（改良版另外在 test_improved.py 測）


def upload(browser, case_id=CASE_OF_REPORTER_A, asset_id=None):
    """上傳一張 640×360 的測試圖，回傳 HTTP 回應。"""
    return browser.post(f"/api/v1/cases/{case_id}/evidence/images",
                        files={"file": ("panel.png", png_bytes(), "image/png")},
                        data={"asset_id": asset_id} if asset_id else None)


def uploaded(browser, case_id=CASE_OF_REPORTER_A) -> str:
    """上傳成功，回傳新的 evidence_id。"""
    response = upload(browser, case_id)
    assert response.status_code == 201, response.text
    return response.json()["data"]["evidence_id"]


def review(browser, evidence_id, reviewer_id, decision="confirm"):
    return browser.patch(f"/api/v1/evidence/{evidence_id}/review",
                         json={"reviewer_id": reviewer_id, "decision": decision, "reason": "對照原圖"})


# ---------- 上傳：案件權限 ----------

def test_reporter_can_only_upload_to_their_own_case():
    assert upload(login("reporter_a")).status_code == 201
    assert_error(upload(login("reporter_b")), 404, "CASE_NOT_FOUND")     # 別人的案件，跟不存在一樣


def test_supervisor_can_upload_to_any_case():
    assert upload(login("supervisor_a"), CASE_OF_REPORTER_B).status_code == 201


def test_technician_uploads_completion_photo_only_on_assigned_case():
    """組長第 7 點：技師只能在指派給自己的案件上傳；存成完工照片。"""
    response = upload(login("technician_a"), CASE_ASSIGNED_TO_TECH_A)
    assert response.status_code == 201, response.text
    record = evidence_store.load_record(response.json()["data"]["evidence_id"])
    assert evidence_store.photo_kind(record) == "completion"
    assert_error(upload(login("technician_b"), CASE_ASSIGNED_TO_TECH_A), 404, "CASE_NOT_FOUND")


def test_reporter_upload_is_a_device_photo():
    evidence_id = uploaded(login("reporter_a"))
    assert evidence_store.photo_kind(evidence_store.load_record(evidence_id)) == "device"


@pytest.mark.parametrize("case_id", [CASE_CLOSED, CASE_REJECTED])
def test_cannot_upload_to_a_finished_case(case_id):
    """docs/06 第 4 節：已結案、已拒絕是終止狀態，不能再加照片（暫定，等組長回覆）。"""
    assert_error(upload(login("supervisor_a"), case_id), 409, "CASE_CLOSED")


def test_unknown_case_returns_not_found():
    assert_error(upload(login("supervisor_a"), "99999999-9999-4999-8999-999999999999"), 404, "CASE_NOT_FOUND")


# ---------- 辨識 ----------

def test_reporter_can_only_run_ocr_on_their_own_upload():
    evidence_id = uploaded(login("supervisor_a"))                       # 主管上傳到報修者 A 的案件
    assert_error(login("reporter_a").post(f"/api/v1/evidence/{evidence_id}/ocr"), 403, "NOT_UPLOADER")
    assert login("supervisor_b").post(f"/api/v1/evidence/{evidence_id}/ocr").status_code == 200


def test_technician_cannot_run_ocr():
    evidence_id = uploaded(login("technician_a"), CASE_ASSIGNED_TO_TECH_A)
    assert_error(login("technician_a").post(f"/api/v1/evidence/{evidence_id}/ocr"), 403, "FORBIDDEN")


# ---------- 覆核：組長第 6 點 ----------

def test_reporter_can_review_only_their_own_upload():
    supervisor, reporter = login("supervisor_a"), login("reporter_a")
    by_supervisor = uploaded(supervisor)
    supervisor.post(f"/api/v1/evidence/{by_supervisor}/ocr")
    assert_error(review(reporter, by_supervisor, "reporter_a"), 403, "NOT_UPLOADER")

    own = uploaded(reporter)
    reporter.post(f"/api/v1/evidence/{own}/ocr")
    assert review(reporter, own, "reporter_a").status_code == 200


def test_reporter_who_lost_case_access_cannot_review(monkeypatch):
    """照片是自己上傳的，但案件已經看不到了（例如案件換人負責），也不能覆核。"""
    reporter = login("reporter_a")
    evidence_id = uploaded(reporter)
    reporter.post(f"/api/v1/evidence/{evidence_id}/ocr")
    from app.modules.evidence_ocr.tests import conftest
    monkeypatch.setitem(conftest.FAKE_CASES[CASE_OF_REPORTER_A], "reporter_id", "reporter_b")
    assert_error(review(reporter, evidence_id, "reporter_a"), 404, "CASE_NOT_FOUND")


@pytest.mark.parametrize("account_id", ["technician_a", "auditor", "admin"])
def test_other_roles_cannot_review(account_id):
    evidence_id = uploaded(login("supervisor_a"))
    assert_error(review(login(account_id), evidence_id, account_id), 403, "FORBIDDEN")


# ---------- 查看 ----------

def test_who_can_read_a_photo():
    evidence_id = uploaded(login("reporter_a"), CASE_ASSIGNED_TO_TECH_A)    # 報修者 A 的案件，指派給技師 A
    url = f"/api/v1/evidence/{evidence_id}"
    for account_id in ("reporter_a", "supervisor_b", "technician_a", "auditor"):
        assert login(account_id).get(url).status_code == 200, account_id
    for account_id in ("reporter_b", "technician_b"):
        assert_error(login(account_id).get(url), 404, "CASE_NOT_FOUND")
    assert_error(login("admin").get(url), 403, "FORBIDDEN")


def test_case_list_respects_case_access():
    uploaded(login("reporter_a"), CASE_ASSIGNED_TO_TECH_A)
    url = f"/api/v1/cases/{CASE_ASSIGNED_TO_TECH_A}/evidence"
    assert login("auditor").get(url).status_code == 200
    assert_error(login("reporter_b").get(url), 404, "CASE_NOT_FOUND")


def test_golden_case_list_does_not_leak_real_uploads():
    """Golden Case 假資料的案件：假資料那一筆誰都看得到，但真的上傳的照片要有案件權限才列出。"""
    real = uploaded(login("reporter_a"), CASE_OF_REPORTER_A)
    url = f"/api/v1/cases/{CASE_OF_REPORTER_A}/evidence"
    owner_sees = [item["evidence_id"] for item in login("reporter_a").get(url).json()["data"]["items"]]
    stranger_sees = [item["evidence_id"] for item in login("reporter_b").get(url).json()["data"]["items"]]
    assert real in owner_sees
    assert real not in stranger_sees and len(stranger_sees) == 1, "只看得到假資料那一筆"


# ---------- 契約第 4.1 節：asset_id 不影響辨識 ----------

def test_asset_id_does_not_change_ocr_result():
    """asset_id 只當關聯資料，不得用來強迫 OCR 輸出特定警報碼（docs/02 第 4.1 節第 79 行）。"""
    reporter = login("reporter_a")
    results = []
    for asset_id in (None, "RTU-07", "E99"):
        response = upload(reporter, asset_id=asset_id)
        evidence_id = response.json()["data"]["evidence_id"]
        assert response.json()["data"]["asset_id"] == asset_id
        data = reporter.post(f"/api/v1/evidence/{evidence_id}/ocr").json()["data"]
        results.append((data["alarm_code"], data["readings"]))
    assert results[0] == results[1] == results[2]


# ---------- 契約第 10 節：重複上傳 ----------

def test_same_photo_twice_in_a_case_is_flagged():
    reporter = login("reporter_a")
    first = upload(reporter).json()
    assert first["warnings"] == []
    second = upload(reporter).json()
    assert second["data"]["evidence_id"] != first["data"]["evidence_id"], "照樣存成新的一筆"
    assert first["data"]["evidence_id"] in second["warnings"][0], "提醒裡指出原本那一筆"


def test_same_photo_in_another_case_is_not_a_duplicate():
    upload(login("supervisor_a"), CASE_OF_REPORTER_A)
    assert upload(login("supervisor_a"), CASE_OF_REPORTER_B).json()["warnings"] == []


# ---------- 組長 10/8：已結案、已拒絕的案件，重新辨識、覆核、更正都要擋掉 ----------

def close_case(monkeypatch, state):
    """照片上傳、辨識之後，案件才結束（模擬真實流程：上傳時案件還開著）。"""
    from app.modules.evidence_ocr.tests import conftest
    monkeypatch.setitem(conftest.FAKE_CASES[CASE_OF_REPORTER_A], "state", state)


@pytest.mark.parametrize("state", ["CLOSED", "REJECTED"])
def test_cannot_rerun_ocr_after_case_finished(monkeypatch, state):
    supervisor = login("supervisor_a")
    evidence_id = uploaded(supervisor)
    assert supervisor.post(f"/api/v1/evidence/{evidence_id}/ocr").status_code == 200
    close_case(monkeypatch, state)
    assert_error(supervisor.post(f"/api/v1/evidence/{evidence_id}/ocr"), 409, "CASE_CLOSED")
    assert len(evidence_store.load_record(evidence_id)["ocr_results"]) == 1, "沒有多存一筆辨識結果"


@pytest.mark.parametrize("state", ["CLOSED", "REJECTED"])
@pytest.mark.parametrize("decision", ["confirm", "correct", "reject", "request_recapture"])
def test_cannot_review_or_correct_after_case_finished(monkeypatch, state, decision):
    supervisor = login("supervisor_a")
    evidence_id = uploaded(supervisor)
    supervisor.post(f"/api/v1/evidence/{evidence_id}/ocr")
    close_case(monkeypatch, state)
    body = {"reviewer_id": "supervisor_a", "decision": decision, "reason": "對照原圖",
            "corrections": {"alarm_code": "E01"} if decision == "correct" else {}}
    assert_error(supervisor.patch(f"/api/v1/evidence/{evidence_id}/review", json=body), 409, "CASE_CLOSED")
    assert evidence_store.load_record(evidence_id).get("reviews", []) == [], "沒有存下任何覆核"


def test_finished_case_photo_can_still_be_viewed(monkeypatch):
    """結案後照片還是看得到（稽核要用），只是不能再改。"""
    supervisor = login("supervisor_a")
    evidence_id = uploaded(supervisor)
    supervisor.post(f"/api/v1/evidence/{evidence_id}/ocr")
    close_case(monkeypatch, "CLOSED")
    assert supervisor.get(f"/api/v1/evidence/{evidence_id}").status_code == 200
