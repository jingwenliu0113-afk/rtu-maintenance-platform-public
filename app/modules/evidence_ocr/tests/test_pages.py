"""
M2 頁面的測試（docs/02 第 8 節；組長 10/5 第 3、4、8 點）：每一頁打得開、依角色顯示對的內容、
原圖預覽轉正而且不帶 EXIF、看不到的照片跟不存在一樣。

頁面由組長接進 app/main.py；還沒接上之前，這裡自己組一個小 app（M2 的 API＋頁面＋共用的靜態檔）。
案件權限用 conftest.py 的假案件清單，不需要資料庫。

    pytest app/modules/evidence_ocr/tests/test_pages.py -q
"""

import io
import re

import numpy as np
import pytest

from fastapi.testclient import TestClient
from PIL import Image

from app.modules.evidence_ocr import evidence_store, ocr_engine, router
from app.modules.evidence_ocr.pages import pages
from app.modules.evidence_ocr.router import MOCK_EVIDENCE_ID
from app.modules.evidence_ocr.tests.conftest import CASE_ASSIGNED_TO_TECH_A, CASE_CLOSED, CASE_OF_REPORTER_A
from app.modules.evidence_ocr.tests.test_evidence_flow import fake_tesseract
from app.modules.evidence_ocr.tests.test_router import make_app
from app.web import install_web


def make_page_app():
    demo = make_app()
    demo.include_router(pages)
    install_web(demo)
    return demo


app = make_page_app()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(ocr_engine, "run_tesseract", fake_tesseract)     # 讀到 ALARM E07、SAT 12.4 C
    monkeypatch.setattr(router, "OCR_METHOD", "baseline")   # 這裡測流程，固定用 baseline（改良版另外在 test_improved.py 測）


def login(account_id=None) -> TestClient:
    browser = TestClient(app)
    if account_id:
        assert browser.post("/api/v1/demo/session", json={"account_id": account_id}).status_code == 200
    return browser


def jpeg_with_rotation(width=400, height=240) -> bytes:
    """
    做一張「像素是橫的、EXIF 記錄要轉 90 度」的 JPEG，像手機直拍的照片。
    左上角塗紅色，轉正之後紅色應該跑到右上角。另外放一個 GPS 欄位，確認預覽不會帶出去。
    """
    pixels = np.full((height, width, 3), 255, dtype=np.uint8)
    pixels[:40, :40] = (255, 0, 0)
    exif = Image.Exif()
    exif[0x0112] = 6                                # Orientation：要順時針轉 90 度才是正的
    exif[0x8825] = {1: "N", 2: (25.0, 2.0, 0.0)}    # GPS（位置資料）
    buffer = io.BytesIO()
    Image.fromarray(pixels).save(buffer, format="JPEG", exif=exif)
    return buffer.getvalue()


def upload(browser, case_id=CASE_OF_REPORTER_A, content=None, name="panel.jpg", content_type="image/jpeg") -> str:
    response = browser.post(f"/api/v1/cases/{case_id}/evidence/images",
                            files={"file": (name, content or jpeg_with_rotation(), content_type)})
    assert response.status_code == 201, response.text
    return response.json()["data"]["evidence_id"]


def ocr_done(browser, case_id=CASE_OF_REPORTER_A) -> str:
    evidence_id = upload(browser, case_id)
    assert browser.post(f"/api/v1/evidence/{evidence_id}/ocr").status_code == 200
    return evidence_id


# ---------- 上傳頁 ----------

def test_upload_page_without_case_lets_you_pick_one():
    """防呆 U1：沒帶案號時從清單選案件，不給輸入框。"""
    reporter = login("reporter_a")
    upload(reporter)
    page = reporter.get("/demo/evidence/upload").text
    assert "要上傳到哪一個案件" in page and 'name="case_id"' not in page
    assert f"?case_id={CASE_OF_REPORTER_A}" in page


def test_upload_page_shows_case_card_and_limits():
    page = login("reporter_a").get(f"/demo/evidence/upload?case_id={CASE_OF_REPORTER_A}").text
    assert 'id="m2-case-card"' in page
    assert "JPEG、PNG、WebP" in page and "最大 10 MB" in page and "短邊至少 200 px" in page


def test_upload_page_explains_case_problems():
    """防呆 U3：看不到的案件、已結束的案件，各自說明。"""
    hidden = login("reporter_b").get(f"/demo/evidence/upload?case_id={CASE_OF_REPORTER_A}")
    assert hidden.status_code == 404 and "找不到這個案件，或你沒有這個案件的權限" in hidden.text
    closed = login("supervisor_a").get(f"/demo/evidence/upload?case_id={CASE_CLOSED}")
    assert closed.status_code == 409 and "已經結束" in closed.text


def test_technician_sees_completion_photo_upload():
    page = login("technician_a").get(f"/demo/evidence/upload?case_id={CASE_ASSIGNED_TO_TECH_A}").text
    assert "上傳完工照片" in page


def test_auditor_is_taken_to_a_page_they_can_use():
    """切換成不能用這一頁的帳號：直接帶到他能用的頁面，並說明為什麼（不顯示「請切換帳號」）。"""
    response = login("auditor").get("/demo/evidence/upload", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/demo/evidence?moved=upload"
    page = login("auditor").get("/demo/evidence/upload").text
    assert "不能使用「上傳照片」，已經帶你到這一頁" in page


def test_admin_has_no_m2_pages():
    """Demo 管理完全沒有 M2 的功能：才顯示共用的「請切換帳號」。"""
    assert login("admin").get("/demo/evidence/upload").status_code == 403


def test_upload_page_links_to_photos_of_the_case():
    browser = login("reporter_a")
    upload(browser)
    page = browser.get(f"/demo/evidence/upload?case_id={CASE_OF_REPORTER_A}").text
    assert f"/demo/evidence?case_id={CASE_OF_REPORTER_A}" in page and "已經有 1 張照片" in page


# ---------- 原圖預覽：組長 10/5 第 3 點 ----------

def test_preview_is_rotated_and_has_no_exif():
    browser = login("reporter_a")
    evidence_id = upload(browser)
    response = browser.get(f"/demo/evidence/{evidence_id}/image")
    assert response.status_code == 200 and response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "no-store"
    preview = Image.open(io.BytesIO(response.content))
    assert preview.size == (240, 400), "依 EXIF 轉正：橫的照片變成直的"
    assert not preview.getexif(), "預覽不帶任何 EXIF（包含 GPS 位置資料）"
    red_corner = np.asarray(preview.convert("RGB"))[:20, -20:]
    assert red_corner[..., 0].mean() > 200 and red_corner[..., 1].mean() < 80, "紅色角落轉到右上角，方向正確"

    record = evidence_store.load_record(evidence_id)
    assert (record["width"], record["height"]) == (240, 400), "存下來的寬高跟預覽同一個方向，OCR 的框才對得上"


def test_original_file_is_kept_unchanged():
    browser = login("reporter_a")
    original = jpeg_with_rotation()
    evidence_id = upload(browser, content=original)
    assert evidence_store.image_path(evidence_store.load_record(evidence_id)).read_bytes() == original


def test_thumbnail_is_small():
    browser = login("reporter_a")
    evidence_id = upload(browser)
    thumb = Image.open(io.BytesIO(browser.get(f"/demo/evidence/{evidence_id}/image?size=thumb").content))
    assert max(thumb.size) <= 320


def test_preview_checks_permission():
    evidence_id = upload(login("reporter_a"))
    assert login().get(f"/demo/evidence/{evidence_id}/image").status_code == 401
    assert login("reporter_b").get(f"/demo/evidence/{evidence_id}/image").status_code == 404
    assert login("admin").get(f"/demo/evidence/{evidence_id}/image").status_code == 403


def test_golden_case_preview_works():
    assert login("supervisor_a").get(f"/demo/evidence/{MOCK_EVIDENCE_ID}/image").status_code == 200


# ---------- 明細頁：依角色顯示 ----------

def test_supervisor_detail_has_review_form_and_boxes():
    browser = login("supervisor_a")
    evidence_id = ocr_done(browser)
    page = browser.get(f"/demo/evidence/{evidence_id}").text
    assert 'id="m2-review-form"' in page and "核對" in page
    assert 'data-m2-box=' in page, "欄位旁有裁切片段"
    assert "E07" in page and "SAT" in page


def test_reporter_can_review_own_upload_only():
    reporter = login("reporter_a")
    own = ocr_done(reporter)
    assert 'id="m2-review-form"' in reporter.get(f"/demo/evidence/{own}").text
    supervisor = login("supervisor_a")
    by_supervisor = ocr_done(supervisor)
    page = reporter.get(f"/demo/evidence/{by_supervisor}").text
    assert 'id="m2-review-form"' not in page and "唯讀" in page


@pytest.mark.parametrize("account_id", ["technician_a", "auditor"])
def test_read_only_roles_see_warning_and_no_form(account_id):
    """防呆 V1、V2：唯讀角色沒有輸入框；還沒確認的值要明說。"""
    evidence_id = ocr_done(login("supervisor_a"), CASE_ASSIGNED_TO_TECH_A)
    page = login(account_id).get(f"/demo/evidence/{evidence_id}").text
    assert 'id="m2-review-form"' not in page and "唯讀" in page
    assert "這些值還沒經過人工確認" in page


def test_auditor_opens_history_tab_first():
    browser = login("supervisor_a")
    evidence_id = ocr_done(browser)
    page = login("auditor").get(f"/demo/evidence/{evidence_id}").text
    assert 'show active" id="m2-tab-history"' in page
    supervisor_page = browser.get(f"/demo/evidence/{evidence_id}").text
    assert 'show active" id="m2-tab-review"' in supervisor_page


def test_rejected_photo_is_marked_not_to_use():
    browser = login("supervisor_a")
    evidence_id = ocr_done(browser)
    browser.patch(f"/api/v1/evidence/{evidence_id}/review",
                  json={"reviewer_id": "supervisor_a", "decision": "reject", "reason": "不是設備畫面"})
    page = login("auditor").get(f"/demo/evidence/{evidence_id}").text
    assert "這張照片的值不要使用" in page


def test_detail_hides_photos_you_cannot_see():
    evidence_id = upload(login("reporter_a"))
    response = login("reporter_b").get(f"/demo/evidence/{evidence_id}")
    assert response.status_code == 404 and "找不到這張照片" in response.text


def test_detail_shows_history_with_before_and_after():
    browser = login("supervisor_a")
    evidence_id = ocr_done(browser)
    browser.patch(f"/api/v1/evidence/{evidence_id}/review",
                  json={"reviewer_id": "supervisor_a", "decision": "correct", "corrections": {"alarm_code": "E01"},
                        "reason": "放大確認"})
    page = browser.get(f"/demo/evidence/{evidence_id}").text
    assert "diff-before" in page and "diff-after" in page and "放大確認" in page
    assert "人工修正（主管 A）" in page


def test_completion_photo_detail():
    evidence_id = upload(login("technician_a"), CASE_ASSIGNED_TO_TECH_A)
    page = login("technician_a").get(f"/demo/evidence/{evidence_id}").text
    assert "完工照片" in page and 'id="m2-review-form"' not in page


def test_golden_case_detail_is_read_only():
    page = login("supervisor_a").get(f"/demo/evidence/{MOCK_EVIDENCE_ID}").text
    assert "Golden Case 的假資料" in page and 'id="m2-review-form"' not in page


# ---------- 覆核收件匣 ----------

def row_groups(page: str, evidence_id: str) -> str:
    """清單裡某一張照片那一列的 data-groups（它屬於哪些分頁）。"""
    match = re.search(rf'data-href="/demo/evidence/{evidence_id}[^"]*" data-groups="([^"]*)"', page)
    assert match, f"清單裡沒有 {evidence_id}"
    return match.group(1)


def test_inbox_is_a_list_and_skips_completion_photos():
    supervisor = login("supervisor_a")
    pending = ocr_done(supervisor)
    done = ocr_done(supervisor)
    supervisor.patch(f"/api/v1/evidence/{done}/review",
                     json={"reviewer_id": "supervisor_a", "decision": "confirm", "reason": "正確"})
    completion = upload(login("technician_a"), CASE_ASSIGNED_TO_TECH_A)

    page = supervisor.get("/demo/evidence/review").text
    assert row_groups(page, pending) == "pending" and row_groups(page, done) == "done"
    assert completion not in page, "完工照片不進收件匣（防呆 Q3）"
    assert 'id="m2-detail"' not in page, "收件匣只有清單，不再把整張照片塞在旁邊"


def test_inbox_cards_are_the_tabs_and_there_is_no_start_button():
    """數字卡就是分頁按鈕（不另外放一排分頁籤）；切換不重新載入；「開始覆核」按鈕拿掉了。"""
    supervisor = login("supervisor_a")
    ocr_done(supervisor)
    page = supervisor.get("/demo/evidence/review").text
    for key in ("pending", "recapture", "done"):
        assert f'data-m2-tab="{key}"' in page
    assert "nav-tabs" not in page and "開始覆核（從等最久的那張）" not in page
    assert "window.history.replaceState" in page, "切換分頁只改網址，不重新載入"


def test_inbox_opens_the_tab_from_the_url():
    page = login("supervisor_a").get("/demo/evidence/review?tab=done").text
    assert 'let current = "done";' in page


def test_inbox_next_photo_after_review():
    supervisor = login("supervisor_a")
    first, second = ocr_done(supervisor), ocr_done(supervisor)
    page = supervisor.get(f"/demo/evidence/{first}?from=review").text
    assert f'"nextUrl": "/demo/evidence/{second}?from=review"' in page, "送出後跳下一張（防呆 Q1）"
    assert "1 / 2" in page and "下一張" in page


def test_inbox_rows_carry_case_and_uploader_for_filters():
    supervisor = login("supervisor_a")
    evidence_id = ocr_done(supervisor, CASE_ASSIGNED_TO_TECH_A)
    page = supervisor.get("/demo/evidence/review").text
    assert re.search(rf'/demo/evidence/{evidence_id}[^>]*data-case="{CASE_ASSIGNED_TO_TECH_A}" data-uploader="supervisor_a"', page)
    assert 'data-m2-filter="case"' in page and 'data-m2-filter="uploader"' in page


def test_reporter_is_taken_away_from_inbox():
    response = login("reporter_a").get("/demo/evidence/review", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/demo/evidence?moved=review"


# ---------- 選單：只顯示這個帳號能用的 ----------

@pytest.mark.parametrize("account_id, shown, hidden", [
    ("supervisor_a", ["覆核收件匣", "上傳照片", "照片清單", "覆核怎麼判斷"], []),
    ("reporter_a", ["上傳照片", "照片清單", "覆核怎麼判斷"], ["覆核收件匣"]),
    ("technician_a", ["上傳完工照片", "照片清單"], ["覆核收件匣", "覆核怎麼判斷"]),
    ("auditor", ["照片清單"], ["覆核收件匣", "上傳照片", "覆核怎麼判斷"]),
])
def test_menu_shows_only_what_the_account_can_use(account_id, shown, hidden):
    page = login(account_id).get("/demo/evidence").text
    menu = page[page.index('class="m2-side"'):page.index("</nav>", page.index('class="m2-side"'))]
    for label in shown:
        assert f"<span>{label}</span>" in menu, (account_id, label)
    for label in hidden:
        assert f"<span>{label}</span>" not in menu, (account_id, label)


def test_inbox_menu_shows_pending_count():
    supervisor = login("supervisor_a")
    ocr_done(supervisor)
    ocr_done(supervisor)
    page = supervisor.get("/demo/evidence").text
    menu = page[page.index('class="m2-side"'):]
    assert "覆核收件匣</span>" in menu and ">2</span>" in menu


# ---------- 照片清單 ----------

def test_photo_list_respects_case_access_and_tabs():
    reporter_a, reporter_b = login("reporter_a"), login("reporter_b")
    evidence_id = ocr_done(reporter_a)
    page = reporter_a.get("/demo/evidence").text
    assert row_groups(page, evidence_id) == "all pending"
    assert evidence_id not in reporter_b.get("/demo/evidence").text
    completion = upload(login("technician_a"), CASE_ASSIGNED_TO_TECH_A)
    assert row_groups(login("technician_a").get("/demo/evidence").text, completion) == "all completion"


def test_photo_list_offers_upload_for_selected_case():
    """選了案件才出現「上傳照片到這個案件」（畫面上切換）；不能上傳的稽核沒有這顆按鈕。"""
    assert 'data-href-template="/demo/evidence/upload?case_id={case}"' in login("reporter_a").get("/demo/evidence").text
    assert "data-m2-upload-here" not in login("auditor").get("/demo/evidence").text


def test_guide_page_for_reviewers_only():
    assert "四種決定什麼時候用" in login("reporter_a").get("/demo/evidence/guide").text
    assert login("technician_a").get("/demo/evidence/guide", follow_redirects=False).status_code == 303


# ---------- 原圖上的位置提示 ----------

def test_unread_values_get_a_guessed_position(monkeypatch):
    """
    模型沒讀出警報碼（讀成 ALARM HOME）、OAD 少了 %：從讀到的文字找出那一行，標成「位置是推測的」，
    讓覆核的人知道去哪裡看；辨識結果本身不變（alarm_code 還是 null，不會拿來猜值）。
    """
    texts = [("ALARM", 0.9, 1), ("HOME", 0.5, 1), ("OAD", 0.9, 2), ("35", 0.8, 2)]
    words = [ocr_engine.OcrWord(text=t, confidence=c, bbox=[i * 60, line * 40, i * 60 + 50, line * 40 + 20],
                                line_id=(1, 1, line)) for i, (t, c, line) in enumerate(texts)]
    monkeypatch.setattr(ocr_engine, "run_tesseract", lambda _pixels: ocr_engine.OcrOutput(
        words=words, raw_text="ALARM HOME\nOAD 35", engine_version="tesseract-5.5.0"))
    browser = login("supervisor_a")
    evidence_id = ocr_done(browser)
    assert browser.get(f"/api/v1/evidence/{evidence_id}").json()["data"]["alarm_code"] is None
    page = browser.get(f"/demo/evidence/{evidence_id}").text
    assert '"key": "alarm_code"' in page and '"boxIsHint": true' in page
    assert page.count("位置是推測的</span>") == 2, "警報碼和 OAD 兩格都標出推測的位置"


# ---------- 組長 10/10 第 D、E 點：低信心候選、重辨識的字 ----------

def fake_improved_with_reread_and_low_confidence(pixels, *, evidence_id, sha256, screen_region=None):
    """
    假的改良版結果：警報碼 E07 是點陣從主引擎的「E@?」認回來的（採用）；SAT 信心太低沒進正式 readings，
    候選值只在追溯細節（details.withheld）裡。
    """
    from app.modules.evidence_ocr import baseline, improved
    data = dict(baseline.run_baseline(pixels, evidence_id=evidence_id, sha256=sha256).data)
    sat = data["readings"][0]
    data["readings"], data["field_confidence"] = [], {"alarm_code": 0.93}
    data["raw_text"] = data["tesseract_text"] = "ALARM E@?\nSAT 12.4 C"
    data["text_source"] = {**data["text_source"], "reread": "dotmatrix-v4"}
    data["text_rereads"] = [{"field": "alarm_code", "engine_text": "E@?", "engine_confidence": 0.7,
                             "candidate_text": "E07", "confidence": 0.93, "bbox": data["alarm_box"],
                             "method": "dotmatrix-v4", "position": {"line": 0, "word": 1}, "adopted": True}]
    withheld = [{"field": "SAT", "reason": "low_confidence", "confidence": 0.5, "threshold": 0.8,
                 "candidate": {**sat, "confidence": 0.5}}]
    return improved.ImprovedResult(data=data, status="needs_review", confidence=0.93, model_version="improved+test",
                                   processing_ms=1, warnings=[], details={"withheld": withheld})


def test_low_confidence_candidate_and_rereads_are_shown_for_review(monkeypatch):
    """覆核頁：低信心的 SAT 顯示候選值並標「需要人工確認」（不是正式值）；詳細資料列出完整全文和重辨識了哪些字。"""
    from app.modules.evidence_ocr import improved
    monkeypatch.setattr(router, "OCR_METHOD", "improved")
    monkeypatch.setattr(improved, "run_improved", fake_improved_with_reread_and_low_confidence)
    browser = login("supervisor_a")
    evidence_id = ocr_done(browser)
    assert all(r["name"] != "SAT" for r in browser.get(f"/api/v1/evidence/{evidence_id}").json()["data"]["readings"])
    page = browser.get(f"/demo/evidence/{evidence_id}").text
    candidate = re.search(r'data-m2-candidate="SAT">(.*?)</div>', page, re.S)
    assert candidate and "12.4" in candidate.group(1) and "需要人工確認" in candidate.group(1)
    assert 'data-m2-candidate="RAT"' not in page, "沒有候選的格子不顯示"
    assert "完整全文" in page and "重辨識的字" in page
    assert re.search(r"E@\?</span>\s*→\s*<span[^>]*>E07</span>", page), "列出主引擎原字 → 模板認的字"


def test_failed_template_reread_is_shown_as_needing_review(monkeypatch):
    """模板認不出警報碼（組長 10/11）：正式值是空的，覆核頁顯示主引擎讀到的原字，說明是模板認不出來、要人工確認。"""
    from app.modules.evidence_ocr import improved

    def fake(pixels, *, evidence_id, sha256, screen_region=None):     # screen_region：第 6 步人工框選，這裡不用
        result = fake_improved_with_reread_and_low_confidence(pixels, evidence_id=evidence_id, sha256=sha256)
        box = result.data["alarm_box"]
        result.data.update(alarm_code=None, alarm_box=None, field_confidence={})
        result.details["withheld"] = [{"field": "alarm_code", "reason": "reread_failed", "engine_text": "E07",
                                       "candidate": {"value": "E07", "confidence": 0.0, "bbox": box}}]
        return result

    monkeypatch.setattr(router, "OCR_METHOD", "improved")
    monkeypatch.setattr(improved, "run_improved", fake)
    browser = login("supervisor_a")
    page = browser.get(f"/demo/evidence/{ocr_done(browser)}").text
    candidate = re.search(r'data-m2-candidate="alarm_code">(.*?)</div>', page, re.S)
    assert candidate and "E07" in candidate.group(1) and "需要人工確認" in candidate.group(1)
    assert "模板認不出來" in candidate.group(1) and "低於門檻" not in candidate.group(1)


def test_screen_option_never_disappears():
    """圖層選項一直都在：baseline 沒有螢幕範圍時變灰、寫原因；有螢幕範圍（Golden Case）時可以勾。"""
    browser = login("supervisor_a")
    baseline_page = browser.get(f"/demo/evidence/{ocr_done(browser)}").text
    assert 'id="m2-layer-screen" data-m2-layer="screen"\n             disabled' in baseline_page
    assert "baseline 不找螢幕，改良版才會有" in baseline_page
    golden_page = browser.get(f"/demo/evidence/{MOCK_EVIDENCE_ID}").text
    assert 'id="m2-layer-screen" data-m2-layer="screen"\n             checked' in golden_page


def test_detail_page_lets_the_server_decide_retries():
    """
    組長 10/5 晚間複查 PR #34：照片頁不再自己先比版本（第一次其實存好了的話，版本已被自己改掉，
    頁面會誤以為是別人改的、擋住原 key 的重送），交給伺服器先判 Idempotency-Key、再比 expected_version。
    """
    browser = login("supervisor_a")
    evidence_id = ocr_done(browser)
    html = browser.get(f"/demo/evidence/{evidence_id}").text
    assert "changedByOthers" not in html and "data-state-token" not in html
    assert "IDEMPOTENCY_KEY_REUSED" in html and "VERSION_CONFLICT" in html


@pytest.mark.parametrize("state", ["CLOSED", "REJECTED"])
def test_finished_case_page_is_read_only(monkeypatch, state):
    """組長 10/8：案件結束後照片頁只能看：不顯示覆核和重新辨識，並說明原因（API 也會擋，見 test_access.py）。"""
    from app.modules.evidence_ocr.tests import conftest
    browser = login("supervisor_a")
    evidence_id = ocr_done(browser)
    monkeypatch.setitem(conftest.FAKE_CASES[CASE_OF_REPORTER_A], "state", state)
    html = browser.get(f"/demo/evidence/{evidence_id}").text
    assert "案件已經結束" in html
    assert ">重新辨識</button>" not in html and ">執行辨識</button>" not in html and 'id="m2-decision"' not in html
