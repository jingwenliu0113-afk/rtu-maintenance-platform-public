"""
M2 失敗情境與人工降級的測試（docs/02 第 10 節：「至少實作並展示，不得只有文件說明」）。

這個檔案從「使用者真的會走的路」測：上傳 → 辨識（改良版）→ 覆核頁看到什麼 → 人工處理後留下什麼。
判斷規則本身（門檻、品質數字）在 test_improved.py、test_screen_quality.py 已經測過，這裡不重複。

    情況 1  照片太糊、反光、裁切 → needs_recapture，不輸出警報碼和讀值，畫面給具體的重拍建議
            （契約的四個動作：靠近、對焦、避開反光、完整框入；照片有哪種問題就標出要做哪一個）
    情況 3  OCR 信心低、警報碼格式不對 → 不硬填（alarm_code=null），覆核頁說明哪一格沒填、為什麼，
            人工對照原圖輸入後，模型的值（修正前）和人工的值（修正後）都留著

    （情況 2「找不到螢幕 → 手動框選」要改 OCR 端點的請求格式，先問組長，這一步不做。）

    pytest app/modules/evidence_ocr/tests/test_fallbacks.py -q
"""

import cv2
import pytest

from app.modules.evidence_ocr import evidence_store, improved, ocr_engine, quality, router, views
from app.modules.evidence_ocr.tests.conftest import CASE_OF_REPORTER_A
from app.modules.evidence_ocr.tests.m2_images import panel_photo
from app.modules.evidence_ocr.tests.test_improved import HIGH, LOW, fake_ocr
from app.modules.evidence_ocr.tests.test_pages import login


# 高斯模糊的核大小：31 會被品質檢查判成 blur（15 的話連螢幕都找不到，會變成另一種結果）
BLUR_KERNEL = 31


@pytest.fixture(autouse=True)
def tesseract_fields_only(monkeypatch):
    """
    跟 test_improved.py 一樣：這裡測的是失敗處理的流程和畫面，假 OCR 的字沒有真的畫在圖上，
    所以關掉點陣重新認字（點陣在 test_dot_matrix.py 另外測）；不關的話，假字的位置認不出來，會被把關規則擋下。
    """
    monkeypatch.setattr(improved, "reread_fields", lambda image, words: (list(words), []))


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """每個測試用自己的暫存資料夾；OCR 端點用改良版（第 5 步，預設就是改良版，這裡寫明）。"""
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(router, "OCR_METHOD", "improved")


def use_ocr(monkeypatch, reader, thresholds=LOW):
    """
    把本機 Tesseract 換成假的（固定回傳某幾行字），並固定信心門檻。
    改良版呼叫 run_tesseract 時會多帶 page_segmentation_mode，假的用 **_ 接住不管。
    """
    monkeypatch.setattr(ocr_engine, "run_tesseract", lambda image, **_: reader(image))
    monkeypatch.setattr(improved, "load_thresholds", lambda *_args, **_kwargs: thresholds)


def png(pixels) -> bytes:
    ok, encoded = cv2.imencode(".png", pixels)
    assert ok
    return encoded.tobytes()


def upload_and_ocr(browser, pixels) -> tuple[str, dict]:
    """上傳一張照片並辨識，回傳 (evidence_id, OCR 回應)。"""
    uploaded = browser.post(f"/api/v1/cases/{CASE_OF_REPORTER_A}/evidence/images",
                            files={"file": ("panel.png", png(pixels), "image/png")})
    assert uploaded.status_code == 201, uploaded.text
    evidence_id = uploaded.json()["data"]["evidence_id"]
    response = browser.post(f"/api/v1/evidence/{evidence_id}/ocr")
    assert response.status_code == 200, response.text
    return evidence_id, response.json()


# ===========================================================================
# 情況 1：照片太糊、反光、裁切 → 要重拍，給具體建議
# ===========================================================================

def test_blurred_photo_needs_recapture_and_outputs_nothing(monkeypatch):
    """契約第 5.3 節：status=needs_review、quality_status=needs_recapture、alarm_code=null、readings=[]。"""
    use_ocr(monkeypatch, lambda _image: pytest.fail("模糊的照片不應該讀字"))
    blurred = cv2.GaussianBlur(panel_photo()[0], (BLUR_KERNEL, BLUR_KERNEL), 0)
    _, envelope = upload_and_ocr(login("supervisor_a"), blurred)

    data = envelope["data"]
    assert envelope["status"] == "needs_review" and envelope["needs_human_review"] is True
    assert (data["quality_status"], data["quality_issues"]) == ("needs_recapture", ["blur"])
    assert data["alarm_code"] is None and data["readings"] == []
    assert quality.ADVICE["blur"] in envelope["warnings"], "要有具體的重拍建議，不是只說「看不清楚」"


@pytest.mark.parametrize("issues, needed", [
    (["blur"], ["focus"]),
    (["glare"], ["glare"]),
    (["overexposed"], ["glare"]),
    (["cropped", "skew"], ["frame"]),
    (["too_small"], ["closer"]),
    ([], ["closer", "focus"]),          # 有畫面但讀不出字（unreadable）：沒有單一原因，先靠近、對焦
])
def test_recapture_steps_mark_what_this_photo_needs(issues, needed):
    """四個動作每次都列出來（使用者記得住），這張照片需要的那幾個另外標出來。"""
    steps = views.recapture_steps("needs_recapture", issues)
    assert [step["title"] for step in steps] == ["靠近", "對焦", "避開反光", "完整框入"]
    assert [step["key"] for step in steps if step["needed"]] == needed


def test_readable_photo_has_no_recapture_steps():
    assert views.recapture_steps("readable", ["skew"]) is None
    assert views.recapture_steps("unrelated", []) is None, "不是設備畫面：要換一張，不是照著要點重拍"


def test_detail_page_shows_recapture_steps_with_the_needed_one_marked(monkeypatch):
    use_ocr(monkeypatch, lambda _image: pytest.fail("模糊的照片不應該讀字"))
    browser = login("supervisor_a")
    evidence_id, _ = upload_and_ocr(browser, cv2.GaussianBlur(panel_photo()[0], (BLUR_KERNEL, BLUR_KERNEL), 0))

    page = browser.get(f"/demo/evidence/{evidence_id}").text
    assert "這張照片需要重拍" in page
    assert 'data-m2-recapture-step="focus" data-needed="true"' in page
    assert 'data-m2-recapture-step="glare" data-needed="false"' in page
    assert "上傳新照片" in page, "要讓人直接去重拍，不用自己找上傳頁"


def test_upload_page_carries_the_same_recapture_steps():
    """上傳頁辨識完如果要重拍，用同一份四個動作（範本裡先放好，JavaScript 依 quality_issues 標出要做的）。"""
    page = login("reporter_a").get(f"/demo/evidence/upload?case_id={CASE_OF_REPORTER_A}").text
    assert 'id="m2-recapture-template"' in page
    for step in views.RECAPTURE_STEPS:
        assert f'data-m2-recapture-step="{step["key"]}"' in page and step["how"] in page


# ===========================================================================
# 情況 3：信心低或警報碼格式不對 → 不硬填，人工對照原圖輸入，保留修正前後
# ===========================================================================

def test_low_confidence_alarm_is_left_blank_for_a_person(monkeypatch):
    use_ocr(monkeypatch, fake_ocr(confidence=0.6), thresholds=HIGH)
    browser = login("supervisor_a")
    evidence_id, envelope = upload_and_ocr(browser, panel_photo()[0])

    assert envelope["data"]["alarm_code"] is None, "信心 0.6 < 門檻 0.9：不輸出"
    assert envelope["status"] == "needs_review"
    assert any("低於門檻" in warning for warning in envelope["warnings"])
    assert browser.get(f"/api/v1/evidence/{evidence_id}").json()["data"]["alarm_code"] is None


def test_badly_formatted_alarm_code_is_not_guessed(monkeypatch):
    """OCR 讀成「E0?」：不能用規則改成 E07（docs/02 第 7.2 節第 3 點）。原始文字留著讓人對照。"""
    use_ocr(monkeypatch, fake_ocr([["ALARM", "E0?"], ["SAT", "12.4", "C"], ["RAT", "22.0", "C"]]))
    _, envelope = upload_and_ocr(login("supervisor_a"), panel_photo()[0])

    assert envelope["data"]["alarm_code"] is None
    assert "ALARM E0?" in envelope["data"]["raw_text"]
    assert envelope["status"] == "needs_review"


def test_detail_page_says_which_fields_were_left_blank_and_why(monkeypatch):
    use_ocr(monkeypatch, fake_ocr(confidence=lambda text: 0.6 if text == "E07" else 0.95), thresholds=HIGH)
    browser = login("supervisor_a")
    evidence_id, _ = upload_and_ocr(browser, panel_photo()[0])

    page = browser.get(f"/demo/evidence/{evidence_id}").text
    assert "系統沒有填的欄位" in page
    assert "警報碼：辨識信心 0.60 低於門檻 0.90" in page


def test_withheld_reasons_are_explained_in_plain_words():
    latest = {"details": {"withheld": [
        {"field": "alarm_code", "reason": "unparseable"},
        {"field": "SAT", "reason": "low_confidence", "confidence": 0.41, "threshold": 0.5},
        {"field": "alarm_code", "reason": "conflict", "candidates": ["E07", "E12"]},
        {"field": "alarm_code", "reason": "alarm_line_not_found"},
    ]}}
    assert [item["text"] for item in views.withheld_fields(latest)] == [
        "警報碼：讀到了，但格式不對（系統不會猜）",
        "送風溫度 SAT：辨識信心 0.41 低於門檻 0.50",
        "警報碼：讀到不只一個警報碼（E07、E12）",
        "警報碼：沒有讀到警報列",
    ]
    assert views.withheld_fields(None) == [] and views.withheld_fields({"details": {}}) == []


def test_manual_entry_keeps_both_the_model_value_and_the_human_value(monkeypatch):
    """契約第 5.5 節、第 10 節：人工輸入不蓋掉模型的結果；修改紀錄看得到修正前 → 修正後。"""
    use_ocr(monkeypatch, fake_ocr(confidence=0.6), thresholds=HIGH)
    browser = login("supervisor_a")
    evidence_id, _ = upload_and_ocr(browser, panel_photo()[0])

    reviewed = browser.patch(f"/api/v1/evidence/{evidence_id}/review", json={
        "reviewer_id": "supervisor_a", "decision": "correct", "reason": "對照原圖輸入",
        "corrections": {"alarm_code": "E07", "readings": [
            {"name": "SAT", "value": 12.4, "unit": "C"}, {"name": "RAT", "value": 22.0, "unit": "C"}]},
    })
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["data"]["model_result"]["alarm_code"] is None, "修正前（模型）"
    assert reviewed.json()["data"]["reviewed_result"]["alarm_code"] == "E07", "修正後（人工）"

    got = browser.get(f"/api/v1/evidence/{evidence_id}").json()["data"]
    assert got["alarm_code"] is None, "契約第 4.2 節的 alarm_code 一直是模型的輸出"
    assert (got["value_source"], got["review_status"]) == ("human_review", "corrected")

    page = browser.get(f"/demo/evidence/{evidence_id}").text
    assert "人工新增（主管 A）" in page and "對照原圖輸入" in page
