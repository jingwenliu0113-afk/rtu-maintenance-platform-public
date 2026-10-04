"""
人工覆核的測試（docs/02 第 3 節第 6 點、第 5.5 節）：真的存下來、模型結果不被改動、
修正值的格式檢查、重送不重複記錄、重新辨識後要重新覆核。

    pytest app/modules/evidence_ocr/tests/test_review.py -q
"""

import pytest

from app.modules.evidence_ocr import evidence_store, ocr_engine, review
from app.modules.evidence_ocr.tests.test_access import uploaded
from app.modules.evidence_ocr.tests.test_evidence_flow import fake_tesseract
from app.modules.evidence_ocr.tests.test_router import assert_error, login


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(ocr_engine, "run_tesseract", fake_tesseract)     # 讀到 ALARM E07、SAT 12.4 C


@pytest.fixture
def supervisor():
    return login("supervisor_a")


@pytest.fixture
def evidence_id(supervisor):
    """一張已經辨識過的照片（模型讀到 E07、SAT 12.4 C）。"""
    evidence_id = uploaded(supervisor)
    assert supervisor.post(f"/api/v1/evidence/{evidence_id}/ocr").status_code == 200
    return evidence_id


def send(browser, evidence_id, decision="confirm", corrections=None, reason="對照原圖確認", reviewer_id="supervisor_a"):
    return browser.patch(f"/api/v1/evidence/{evidence_id}/review",
                         json={"reviewer_id": reviewer_id, "decision": decision,
                               "corrections": corrections or {}, "reason": reason})


# ---------- 存下來，而且模型結果不被改動 ----------

def test_correction_is_saved_and_model_result_is_kept(supervisor, evidence_id):
    response = send(supervisor, evidence_id, "correct", {"alarm_code": "E01"}, "反光，放大確認是 E01")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["review_status"] == "corrected"
    assert data["model_result"]["alarm_code"] == "E07"
    assert data["reviewed_result"]["alarm_code"] == "E01"

    record = evidence_store.load_record(evidence_id)
    assert record["ocr_results"][-1]["data"]["alarm_code"] == "E07", "模型的結果原封不動"
    saved = record["reviews"][-1]
    assert (saved["reviewer_id"], saved["role"], saved["reason"]) == ("supervisor_a", "supervisor", "反光，放大確認是 E01")
    assert saved["before"]["alarm_code"] == "E07" and saved["after"]["alarm_code"] == "E01", "修改前後的值"
    for field in ("action", "request_id", "created_at", "ocr_result_id"):
        assert saved[field], f"稽核紀錄要的欄位 {field}"


def test_get_shows_current_review_status(supervisor, evidence_id):
    before = supervisor.get(f"/api/v1/evidence/{evidence_id}").json()
    assert (before["data"]["review_status"], before["needs_human_review"]) == ("unreviewed", True)
    send(supervisor, evidence_id, "confirm")
    after = supervisor.get(f"/api/v1/evidence/{evidence_id}").json()
    assert (after["data"]["review_status"], after["needs_human_review"]) == ("confirmed", False)
    assert after["data"]["alarm_code"] == "E07"


def test_second_review_records_previous_value_as_before(supervisor, evidence_id):
    send(supervisor, evidence_id, "correct", {"alarm_code": "E01"})
    send(supervisor, evidence_id, "correct", {"alarm_code": "E08"}, "再次放大，是 E08")
    reviews = evidence_store.load_record(evidence_id)["reviews"]
    assert len(reviews) == 2, "每一次覆核都留下來"
    assert reviews[1]["before"]["alarm_code"] == "E01" and reviews[1]["after"]["alarm_code"] == "E08"


@pytest.mark.parametrize("decision", ["reject", "request_recapture"])
def test_reject_and_recapture_leave_no_usable_value(supervisor, evidence_id, decision):
    data = send(supervisor, evidence_id, decision, reason="不是設備畫面").json()["data"]
    assert data["review_status"] == "rejected" and data["reviewed_result"] is None
    assert (data["quality_status"] == "needs_recapture") == (decision == "request_recapture")


def test_rerunning_ocr_needs_a_new_review(supervisor, evidence_id):
    send(supervisor, evidence_id, "confirm")
    supervisor.post(f"/api/v1/evidence/{evidence_id}/ocr")
    assert supervisor.get(f"/api/v1/evidence/{evidence_id}").json()["data"]["review_status"] == "unreviewed"


# ---------- 冪等：重送不重複記錄 ----------

def test_identical_resend_is_recorded_once(supervisor, evidence_id):
    first = send(supervisor, evidence_id, "confirm").json()
    second = send(supervisor, evidence_id, "confirm").json()
    assert first["request_id"] == second["request_id"], "回傳原本那一筆"
    assert len(evidence_store.load_record(evidence_id)["reviews"]) == 1


def test_resend_after_someone_else_changed_it_is_a_new_review(evidence_id):
    send(login("supervisor_a"), evidence_id, "confirm")
    send(login("supervisor_b"), evidence_id, "correct", {"alarm_code": "E01"}, reviewer_id="supervisor_b")
    send(login("supervisor_a"), evidence_id, "confirm")
    assert len(evidence_store.load_record(evidence_id)["reviews"]) == 3


# ---------- 防呆：請求內容的檢查 ----------

def test_reason_must_not_be_blank(supervisor, evidence_id):
    assert_error(send(supervisor, evidence_id, reason="   "), 400, "REASON_REQUIRED")


def test_correction_with_same_values_is_rejected(supervisor, evidence_id):
    """防呆 R4：選了修正，但值跟模型一樣。"""
    assert_error(send(supervisor, evidence_id, "correct", {"alarm_code": "E07"}), 400, "CORRECTIONS_UNCHANGED")


@pytest.mark.parametrize("corrections", [
    {"alarm_code": "E7"},                                                   # 警報碼格式不對
    {"alarm_code": "X01"},
    {"readings": [{"name": "SAT", "value": "abc", "unit": "C"}]},           # 數值不是數字
    {"readings": [{"name": "SAT", "value": 12, "unit": "F"}]},              # 單位不在白名單
    {"readings": [{"name": "XYZ", "value": 12, "unit": "C"}]},              # 名稱不認得
    {"readings": [{"name": "SAT", "value": 1, "unit": "C"}, {"name": "SAT", "value": 2, "unit": "C"}]},
    {"quality_status": "readable"},                                         # 只能改警報碼和讀值
])
def test_invalid_corrections_are_rejected(supervisor, evidence_id, corrections):
    """防呆 R5、R6：修正值的格式，後端用跟解析規則同一組規則再檢查一次。"""
    assert_error(send(supervisor, evidence_id, "correct", corrections), 400, "INVALID_CORRECTIONS")


def test_alarm_code_can_be_corrected_to_none(supervisor, evidence_id):
    """畫面上其實沒有警報碼：修正成 null。"""
    data = send(supervisor, evidence_id, "correct", {"alarm_code": None}, "畫面上沒有警報").json()["data"]
    assert data["reviewed_result"]["alarm_code"] is None


def test_lowercase_alarm_code_is_normalized(supervisor, evidence_id):
    data = send(supervisor, evidence_id, "correct", {"alarm_code": " e01 "}).json()["data"]
    assert data["reviewed_result"]["alarm_code"] == "E01"


def test_cannot_review_before_ocr(supervisor):
    evidence_id = uploaded(supervisor)
    assert_error(send(supervisor, evidence_id), 409, "OCR_NOT_RUN")


# ---------- 要逐格核對的欄位（防呆 R1、R2）----------

def test_without_threshold_every_field_must_be_checked():
    """門檻還沒決定：警報碼和 SAT、RAT、OAD 全部要核對，模型沒讀到的 OAD 也要（不能整格不見）。"""
    data = {"alarm_code": "E07", "readings": [{"name": "SAT"}, {"name": "RAT"}],
            "field_confidence": {"alarm_code": 0.99, "SAT": 0.99, "RAT": 0.2}}
    assert review.fields_to_check(data) == ["alarm_code", "SAT", "RAT", "OAD"]


def test_with_threshold_only_low_confidence_or_missing_fields(monkeypatch):
    monkeypatch.setattr(review, "REVIEW_CONFIDENCE_THRESHOLD", 0.8)
    data = {"alarm_code": "E07", "readings": [{"name": "SAT"}, {"name": "RAT"}],
            "field_confidence": {"alarm_code": 0.99, "SAT": 0.99, "RAT": 0.2}}
    assert review.fields_to_check(data) == ["RAT", "OAD"], "低信心的 RAT，和沒讀到的 OAD"


def test_missing_alarm_code_must_still_be_checked(monkeypatch):
    """讀不到警報碼也要核對：要人確認「畫面上真的沒有警報碼」。"""
    monkeypatch.setattr(review, "REVIEW_CONFIDENCE_THRESHOLD", 0.8)
    assert review.fields_to_check({"alarm_code": None, "readings": [], "field_confidence": {}}) == [
        "alarm_code", "SAT", "RAT", "OAD"]
