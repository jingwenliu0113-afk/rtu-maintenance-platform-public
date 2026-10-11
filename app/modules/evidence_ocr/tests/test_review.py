"""
人工覆核的測試（docs/02 第 3 節第 6 點、第 5.5 節）：真的存下來、模型結果不被改動、
修正值的格式檢查、重送不重複記錄、重新辨識後要重新覆核。

    pytest app/modules/evidence_ocr/tests/test_review.py -q
"""

import pytest


from app.modules.evidence_ocr import evidence_store, ocr_engine, review, router
from app.modules.evidence_ocr.tests.test_access import uploaded
from app.modules.evidence_ocr.tests.test_evidence_flow import fake_tesseract
from app.modules.evidence_ocr.tests.test_router import assert_error, login


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(ocr_engine, "run_tesseract", fake_tesseract)     # 讀到 ALARM E07、SAT 12.4 C
    monkeypatch.setattr(router, "OCR_METHOD", "baseline")   # 這裡測流程，固定用 baseline（改良版另外在 test_improved.py 測）


@pytest.fixture
def supervisor():
    return login("supervisor_a")


@pytest.fixture
def evidence_id(supervisor):
    """一張已經辨識過的照片（模型讀到 E07、SAT 12.4 C）。"""
    evidence_id = uploaded(supervisor)
    assert supervisor.post(f"/api/v1/evidence/{evidence_id}/ocr").status_code == 200
    return evidence_id


def send(browser, evidence_id, decision="confirm", corrections=None, reason="對照原圖確認", reviewer_id="supervisor_a",
         key=None, expected_version=None):
    body = {"reviewer_id": reviewer_id, "decision": decision, "corrections": corrections or {}, "reason": reason}
    if expected_version is not None:
        body["expected_version"] = expected_version
    return browser.patch(f"/api/v1/evidence/{evidence_id}/review", json=body,
                         headers={"Idempotency-Key": key} if key else {})


def current(browser, evidence_id):
    """GET 的 data。"""
    return browser.get(f"/api/v1/evidence/{evidence_id}").json()["data"]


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


# ---------- GET、列表同時給模型原值和人工的值（PR #34 審查第 1 點）----------
# 契約第 4.2 節原有的欄位意思不變（一律是模型的輸出），人工的值只放在新增的欄位

def test_get_shows_model_value_and_reviewed_value(supervisor, evidence_id):
    before = current(supervisor, evidence_id)
    assert (before["alarm_code"], before["value_source"], before["reviewed_result"]) == ("E07", "model", None)
    assert before["model_result"]["alarm_code"] == "E07"

    send(supervisor, evidence_id, "correct", {"alarm_code": "E01"}, "反光，放大確認是 E01")
    response = supervisor.get(f"/api/v1/evidence/{evidence_id}").json()
    data = response["data"]
    assert data["alarm_code"] == "E07", "原有的 alarm_code 意思不變：模型讀到的"
    assert data["model_result"]["alarm_code"] == "E07"
    assert data["reviewed_result"]["alarm_code"] == "E01", "人工修正後的值"
    assert (data["value_source"], data["review_status"], response["needs_human_review"]) == (
        "human_review", "corrected", False)


def test_review_does_not_change_existing_fields(supervisor, evidence_id):
    """覆核前後，GET 原有的欄位（契約第 4.2 節）一模一樣；變的只有覆核狀態和新增的欄位。"""
    added = {"model_result", "reviewed_result", "value_source", "version", "review_status"}
    before = current(supervisor, evidence_id)
    send(supervisor, evidence_id, "correct", {"alarm_code": None, "readings": []}, "畫面上沒有警報和讀值")
    after = current(supervisor, evidence_id)
    assert {key: value for key, value in after.items() if key not in added} == {
        key: value for key, value in before.items() if key not in added}


def test_corrected_reading_is_in_reviewed_result(supervisor, evidence_id):
    send(supervisor, evidence_id, "correct", {"readings": [{"name": "SAT", "value": 12.0, "unit": "C"}]})
    data = current(supervisor, evidence_id)
    assert data["readings"][0]["value"] == 12.4, "原有的 readings 意思不變：模型讀到的（含信心、位置）"
    assert data["readings"][0]["confidence"] is not None
    assert data["reviewed_result"]["readings"] == [{"name": "SAT", "value": 12.0, "unit": "C"}]


def test_list_shows_model_value_and_reviewed_value(supervisor, evidence_id):
    case_id = current(supervisor, evidence_id)["case_id"]
    send(supervisor, evidence_id, "correct", {"alarm_code": "E01"})
    items = supervisor.get(f"/api/v1/cases/{case_id}/evidence").json()["data"]["items"]
    item = next(item for item in items if item["evidence_id"] == evidence_id)
    assert (item["alarm_code"], item["reviewed_alarm_code"], item["value_source"]) == ("E07", "E01", "human_review")
    assert (item["review_status"], item["needs_human_review"]) == ("corrected", False)


def test_list_item_without_review(supervisor, evidence_id):
    case_id = current(supervisor, evidence_id)["case_id"]
    items = supervisor.get(f"/api/v1/cases/{case_id}/evidence").json()["data"]["items"]
    item = next(item for item in items if item["evidence_id"] == evidence_id)
    assert (item["reviewed_alarm_code"], item["value_source"], item["needs_human_review"]) == (None, "model", True)


def test_rejected_photo_has_no_reviewed_value(supervisor, evidence_id):
    send(supervisor, evidence_id, "request_recapture", reason="反光太嚴重")
    response = supervisor.get(f"/api/v1/evidence/{evidence_id}").json()
    assert (response["data"]["reviewed_result"], response["data"]["value_source"]) == (None, "model")
    assert (response["data"]["review_status"], response["needs_human_review"]) == ("rejected", True)
    assert response["data"]["quality_status"] == "readable", "原有的 quality_status 意思不變：模型的品質判斷"


# ---------- 部分修正以目前人工確認或修正後的值為基底（第 2 點）----------

def test_second_partial_correction_keeps_earlier_correction(supervisor, evidence_id):
    send(supervisor, evidence_id, "correct", {"alarm_code": "E01"})
    data = send(login("supervisor_b"), evidence_id, "correct", {"readings": [{"name": "SAT", "value": 12.0, "unit": "C"}]},
                "SAT 是 12.0", reviewer_id="supervisor_b").json()["data"]
    assert data["reviewed_result"]["alarm_code"] == "E01", "第一次改好的警報碼不會被還原成 E07"
    assert data["reviewed_result"]["readings"] == [{"name": "SAT", "value": 12.0, "unit": "C"}]
    assert current(supervisor, evidence_id)["reviewed_result"]["alarm_code"] == "E01"
    second = evidence_store.load_record(evidence_id)["reviews"][-1]
    assert second["before"]["alarm_code"] == "E01" and second["after"]["alarm_code"] == "E01"


def test_confirm_after_correction_keeps_corrected_value(supervisor, evidence_id):
    send(supervisor, evidence_id, "correct", {"alarm_code": "E01"})
    data = send(login("supervisor_b"), evidence_id, "confirm", reviewer_id="supervisor_b").json()["data"]
    assert data["reviewed_result"]["alarm_code"] == "E01", "確認的是畫面上看到的 E01，不是模型的 E07"
    assert data["review_status"] == "corrected", "值跟模型不一樣，狀態仍是 corrected"


def test_correcting_back_to_model_value_is_confirmed(supervisor, evidence_id):
    send(supervisor, evidence_id, "correct", {"alarm_code": "E01"})
    data = send(supervisor, evidence_id, "correct", {"alarm_code": "E07"}, "看錯了，還是 E07").json()["data"]
    assert (data["reviewed_result"]["alarm_code"], data["review_status"]) == ("E07", "confirmed")


def test_correction_same_as_current_value_is_rejected(supervisor, evidence_id):
    send(supervisor, evidence_id, "correct", {"alarm_code": "E01"})
    assert_error(send(supervisor, evidence_id, "correct", {"alarm_code": "E01"}, "再改一次"), 400,
                 "CORRECTIONS_UNCHANGED")


# ---------- Idempotency-Key 與版本：舊頁面、重送不會蓋掉新的判斷（第 3 點）----------

def test_resend_with_same_key_after_someone_else_reviewed_returns_original(evidence_id):
    supervisor_a, supervisor_b = login("supervisor_a"), login("supervisor_b")
    first = send(supervisor_a, evidence_id, "confirm", key="page-a-1").json()
    send(supervisor_b, evidence_id, "correct", {"alarm_code": "E01"}, reviewer_id="supervisor_b", key="page-b-1")
    again = send(supervisor_a, evidence_id, "confirm", key="page-a-1")
    assert again.status_code == 200, again.text
    assert again.json()["request_id"] == first["request_id"], "回傳原本那一筆"
    assert len(evidence_store.load_record(evidence_id)["reviews"]) == 2, "沒有新增第 3 筆"
    assert current(supervisor_a, evidence_id)["reviewed_result"]["alarm_code"] == "E01", "B 的判斷沒有被蓋回去"


def test_same_key_with_different_content_is_rejected(supervisor, evidence_id):
    send(supervisor, evidence_id, "confirm", key="page-a-1")
    assert_error(send(supervisor, evidence_id, "correct", {"alarm_code": "E01"}, key="page-a-1"), 409,
                 "IDEMPOTENCY_KEY_REUSED")
    assert len(evidence_store.load_record(evidence_id)["reviews"]) == 1


def test_idempotency_key_is_saved_with_the_review(supervisor, evidence_id):
    send(supervisor, evidence_id, "confirm", key="page-a-1")
    saved = evidence_store.load_record(evidence_id)["reviews"][-1]
    assert saved["idempotency_key"] == "page-a-1" and saved["request_fingerprint"]


def test_version_goes_up_with_every_review(supervisor, evidence_id):
    version = current(supervisor, evidence_id)["version"]
    data = send(supervisor, evidence_id, "confirm", expected_version=version).json()["data"]
    assert data["version"] == version + 1 == current(supervisor, evidence_id)["version"]


def test_stale_page_cannot_overwrite_newer_review(evidence_id):
    """A 開著頁面（版本 v），B 先覆核了；A 用舊版本送出 → 409，B 的判斷留著。"""
    supervisor_a, supervisor_b = login("supervisor_a"), login("supervisor_b")
    seen_by_a = current(supervisor_a, evidence_id)["version"]
    send(supervisor_b, evidence_id, "correct", {"alarm_code": "E01"}, reviewer_id="supervisor_b",
         expected_version=seen_by_a)
    response = send(supervisor_a, evidence_id, "confirm", expected_version=seen_by_a)
    assert_error(response, 409, "VERSION_CONFLICT")
    assert response.json()["error"]["details"] == {"expected_version": seen_by_a, "current_version": seen_by_a + 1}
    assert len(evidence_store.load_record(evidence_id)["reviews"]) == 1
    assert current(supervisor_a, evidence_id)["reviewed_result"]["alarm_code"] == "E01"


def test_rerun_ocr_also_changes_version(supervisor, evidence_id):
    seen = current(supervisor, evidence_id)["version"]
    supervisor.post(f"/api/v1/evidence/{evidence_id}/ocr")
    assert_error(send(supervisor, evidence_id, "confirm", expected_version=seen), 409, "VERSION_CONFLICT")


def test_retry_after_success_returns_original_even_with_old_version(supervisor, evidence_id):
    """第一次其實存好了、只是回應沒收到：用同一個 key 重送，回原本那一筆，不是 409。"""
    seen = current(supervisor, evidence_id)["version"]
    first = send(supervisor, evidence_id, "confirm", key="page-a-1", expected_version=seen).json()
    again = send(supervisor, evidence_id, "confirm", key="page-a-1", expected_version=seen)
    assert again.status_code == 200 and again.json()["request_id"] == first["request_id"]


def test_expected_version_is_optional(supervisor, evidence_id):
    """expected_version 選填（組長核准必填前，舊的呼叫方式照常可用）。"""
    assert send(supervisor, evidence_id, "confirm").status_code == 200


# ---------- 組長 10/5 晚間複查 PR #34（fbef17e） ----------

def test_identical_correction_resend_without_key_returns_original(supervisor, evidence_id):
    """
    沒帶 Idempotency-Key 的同一個「修正」重送：第二次要認出是同一個請求、回原本的成功結果，只留 1 筆。
    （之前第二次會回 400 CORRECTIONS_UNCHANGED：第一次存好後，目前的值已經是修正後的值。）
    """
    first = send(supervisor, evidence_id, "correct", {"alarm_code": "E01"}, "反光，放大確認是 E01")
    second = send(supervisor, evidence_id, "correct", {"alarm_code": "E01"}, "反光，放大確認是 E01")
    assert (first.status_code, second.status_code) == (200, 200), second.text
    assert second.json()["data"] == first.json()["data"]
    assert len(evidence_store.load_record(evidence_id)["reviews"]) == 1


def test_lost_response_retry_with_same_key_and_old_version_returns_original(supervisor, evidence_id):
    """
    第一次已經存好、只是回應沒收到：頁面用同一個 key、同一個（已經過期的）版本重送。
    伺服器先看 key → 回原本那一筆（200），不是 409 VERSION_CONFLICT，也不會多存一筆。
    """
    seen = current(supervisor, evidence_id)["version"]
    first = send(supervisor, evidence_id, "correct", {"alarm_code": "E01"}, "反光", key="page-1",
                 expected_version=seen)
    retry = send(supervisor, evidence_id, "correct", {"alarm_code": "E01"}, "反光", key="page-1",
                 expected_version=seen)
    assert (first.status_code, retry.status_code) == (200, 200), retry.text
    assert retry.json()["data"] == first.json()["data"]
    assert len(evidence_store.load_record(evidence_id)["reviews"]) == 1

