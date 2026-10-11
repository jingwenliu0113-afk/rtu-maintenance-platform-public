"""
M2 第 6 步情況 2：找不到螢幕（或自動找錯）→ 使用者手動框出螢幕，再重新辨識（docs/02 第 7.2 節第 1 點、第 10 節）。

組長 10/10 的做法：
    1. 辨識 API（POST /api/v1/evidence/{evidence_id}/ocr）加一個可選的 screen_region（螢幕四個角的原圖座標）；
       沒傳就跟原本一樣自動找螢幕
    2. 每次重跑另外留一筆 OCR 紀錄（不蓋掉前一次）
    3. 要檢查座標、權限，以及框選之後的照片品質（框了還是模糊，照樣要重拍）
    4. 人工框選的成績另外列（評估報告多一欄，不混進「模型自己找螢幕」的成績）

    pytest app/modules/evidence_ocr/tests/test_manual_screen.py -q
"""

import cv2
import numpy as np
import pytest

from app.modules.evidence_ocr import evaluation, evidence_store, improved, screen
from app.modules.evidence_ocr.tests.conftest import CASE_OF_REPORTER_A
from app.modules.evidence_ocr.tests.m2_images import panel_photo
from app.modules.evidence_ocr.tests.test_fallbacks import (  # noqa: F401（isolated、tesseract_fields_only 是自動套用的 fixture）
    isolated, png, tesseract_fields_only, upload_and_ocr, use_ocr)
from app.modules.evidence_ocr.tests.test_improved import LOW, fake_ocr
from app.modules.evidence_ocr.tests.test_pages import login

# panel_photo() 的面板四個角（1280×960 的照片，面板正面放在中間）
PANEL = [[320, 240], [960, 240], [960, 600], [320, 600]]


def ocr_url(evidence_id: str) -> str:
    return f"/api/v1/evidence/{evidence_id}/ocr"


# ===========================================================================
# 一、座標檢查（screen.check_manual_region）
# ===========================================================================

def test_corners_in_any_order_are_put_in_the_contract_order():
    """使用者可能從任何一個角開始、照任何順序點（連成交叉也沒關係）；存下來一律是 左上、右上、右下、左下。"""
    quad = screen.check_manual_region([[960, 600], [320, 240], [320, 600], [960, 240]], 1280, 960)
    assert quad.tolist() == PANEL


@pytest.mark.parametrize("points, reason", [
    ([[320, 240], [1400, 240], [960, 600], [320, 600]], "outside_image"),     # 超出圖片右邊
    ([[320, 240], [960, 240], [960, -5], [320, 600]], "outside_image"),       # 負的座標
    ([[320, 240], [640, 240], [960, 240], [640, 600]], "not_convex"),         # 三個點在一條直線上（只是三角形）
    ([[320, 240], [640, 300], [960, 240], [640, 600]], "not_convex"),         # 凹進去的四邊形
    ([[320, 240], [330, 240], [330, 250], [320, 250]], "too_small"),          # 只有 10×10
    ([[320, 240], [320, 240], [960, 600], [320, 600]], "not_convex"),         # 兩個點重疊
])
def test_bad_regions_are_refused_with_a_reason(points, reason):
    with pytest.raises(screen.ManualRegionError) as caught:
        screen.check_manual_region(points, 1280, 960)
    assert caught.value.reason == reason
    assert caught.value.message, "要有給人看的說明"


def test_a_small_screen_in_a_big_phone_photo_can_be_framed():
    """
    手機照片裡螢幕可能只占整張的 0.6%～1%（開發組 PHONE-003、012 等，screen.py 開頭的限制）。
    以前框的面積下限是照片的 1%，這種合法的框會被擋下，使用者在畫面上送不出、評估也悄悄改用自動找螢幕。
    """
    # 4032×3024 的照片裡 280×170 的螢幕：約占 0.4%
    quad = screen.check_manual_region([[1800, 1400], [2080, 1400], [2080, 1570], [1800, 1570]], 4032, 3024)
    assert quad.shape == (4, 2)


def test_a_point_on_the_image_edge_is_allowed():
    """螢幕剛好貼到照片邊緣（近拍）時，點會在邊界上，要接受。"""
    quad = screen.check_manual_region([[0, 0], [1280, 0], [1280, 960], [0, 960]], 1280, 960)
    assert quad.shape == (4, 2)


# ---------- 四點排序（組長 10/11：合法的凸四邊形不能被誤擋；沿外框排序，再決定起點和方向）----------

# 組長測到的例子：1280×960 圖裡轉 45 度的菱形。以前用「x+y 最小是左上角」排，兩個角的 x+y 一樣，會挑到同一個點兩次
DIAMOND = [[640, 180], [940, 480], [640, 780], [340, 480]]


def rotated_rectangle(angle: float, center=(640, 480), size=(500, 300)) -> list[list[float]]:
    """以 center 為中心、寬高 size 的長方形，轉 angle 度（圖片座標，y 往下）。回傳四個角（還沒排序）。"""
    w, h = size
    corners = np.array([[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]])
    theta = np.radians(angle)
    rotation = np.array([[np.cos(theta), -np.sin(theta)], [np.sin(theta), np.cos(theta)]])
    return (corners @ rotation.T + np.array(center)).round().tolist()


def is_clockwise_and_starts_at_top_edge(quad: np.ndarray) -> bool:
    """排好的四邊形：順時針（圖片座標）、嚴格凸，而且第一條邊（第 1 → 第 2 點）是最上面那條邊。"""
    crosses = [np.cross(quad[(i + 1) % 4] - quad[i], quad[(i + 2) % 4] - quad[(i + 1) % 4]) for i in range(4)]
    mids = [(quad[i][1] + quad[(i + 1) % 4][1]) / 2 for i in range(4)]
    return all(c > 0 for c in crosses) and mids[0] == min(mids)


def test_diamond_is_accepted():
    quad = screen.check_manual_region(DIAMOND, 1280, 960)
    # 最上面的邊有兩條一樣高（左上、右上）時，取中點比較左邊的那條：起點是左邊的角，順時針
    assert quad.tolist() == [[340, 480], [640, 180], [940, 480], [640, 780]]


@pytest.mark.parametrize("points", [
    DIAMOND,
    PANEL,
    [[300, 250], [1000, 200], [950, 700], [350, 650]],          # 透視框（斜拍）
    *[rotated_rectangle(angle) for angle in (0, 15, 30, 44, 45, 46, 60, 90, 120, 135, 170)],
])
def test_any_click_order_gives_the_same_clockwise_quad(points):
    """24 種點擊順序（從哪個角開始、順時針或逆時針、連成交叉）都要排成同一個四邊形。"""
    from itertools import permutations
    results = {tuple(map(tuple, screen.check_manual_region(list(order), 1280, 960).tolist()))
               for order in permutations(points)}
    assert len(results) == 1
    assert is_clockwise_and_starts_at_top_edge(np.array(next(iter(results)), dtype=float))


def test_rectify_uses_the_same_order_as_the_check():
    """檢查排好的順序，轉正時不能被重新排過（以前 screen_from_region 會再用舊的排法排一次）。"""
    checked = screen.check_manual_region(DIAMOND, 1280, 960)
    found = screen.screen_from_region(panel_photo()[0], checked)
    assert found.quad.tolist() == checked.tolist()


def test_rotated_panel_framed_by_hand_comes_out_upright():
    """面板轉 45 度放進照片：框選後轉正，字要是正的（量得到排成一排的字）。"""
    corners = [[340, 480], [640, 180], [940, 480], [640, 780]]       # 面板的左上、右上、右下、左下
    photo = panel_photo(corners=corners)[0]
    quad = screen.check_manual_region([corners[2], corners[0], corners[3], corners[1]], 1280, 960)
    found = screen.screen_from_region(photo, quad)
    assert found.quad.tolist() == corners
    assert found.text_marks >= screen.MIN_TEXT_MARKS


def test_manual_region_measures_the_text_inside_it():
    """手動框只給四個角；字多高要在框裡面量（之後轉正放大、判斷字太小都要用）。"""
    found = screen.screen_from_region(panel_photo()[0], np.array(PANEL, dtype=np.float32))
    assert found.quad.tolist() == PANEL
    assert found.text_marks >= screen.MIN_TEXT_MARKS
    assert 15 < found.char_height < 40, "panel_photo 的字大約 25 像素高"


# ===========================================================================
# 二、改良版：用人工框的範圍辨識
# ===========================================================================

def test_manual_region_skips_automatic_search_and_is_marked(monkeypatch):
    monkeypatch.setattr(screen, "find_screen", lambda _pixels: pytest.fail("有人工框選就不要自動找螢幕"))
    result = improved.run_improved(panel_photo()[0], evidence_id="e", sha256="s", ocr=fake_ocr(), thresholds=LOW,
                                   screen_region=np.array(PANEL, dtype=np.float32))
    assert result.data["quality_status"] == "readable" and result.data["alarm_code"] == "E07"
    assert result.data["screen_source"] == "manual"
    assert result.data["screen_region"] == PANEL
    assert f"+{improved.MANUAL_SCREEN_VERSION}+" in result.model_version
    assert screen.SCREEN_VERSION not in result.model_version, "沒有用到自動找螢幕，不能寫它的版本"
    assert result.details["screen_source"] == "manual"


def test_automatic_search_is_marked_auto():
    result = improved.run_improved(panel_photo()[0], evidence_id="e", sha256="s", ocr=fake_ocr(), thresholds=LOW)
    assert result.data["screen_source"] == "auto"
    assert f"+{screen.SCREEN_VERSION}+" in result.model_version


def test_rejected_photos_also_say_where_the_screen_came_from():
    blank = improved.run_improved(np.full((360, 640, 3), 15, np.uint8), evidence_id="e", sha256="s",
                                  ocr=fake_ocr(), thresholds=LOW)
    assert blank.data["quality_status"] == "needs_recapture" and blank.data["screen_source"] == "auto"


def test_framed_region_still_gets_a_quality_check():
    """框對了位置，但框裡面是糊的：照樣判模糊、請重拍，不讀字（組長：框選後的品質也要檢查）。"""
    blurred = cv2.GaussianBlur(panel_photo()[0], (31, 31), 0)
    ocr = fake_ocr()
    result = improved.run_improved(blurred, evidence_id="e", sha256="s", ocr=ocr, thresholds=LOW,
                                   screen_region=np.array(PANEL, dtype=np.float32))
    assert (result.data["quality_status"], result.data["quality_issues"]) == ("needs_recapture", ["blur"])
    assert result.data["screen_source"] == "manual" and result.data["alarm_code"] is None
    assert ocr.calls == []


def test_framed_blank_screen_is_blank_not_unrelated():
    """
    框到一個沒有顯示內容的螢幕：要判 blank（請確認螢幕有開再拍），不能判成「不是設備畫面」。
    自動找螢幕時，空白螢幕本來就找不到、在「找不到螢幕」那一步判 blank；人工框了就跳過那一步，所以另外檢查
    （開發組 NEG-004、009、014 人工框選時被判成 unrelated 才發現）。
    """
    empty_panel = panel_photo(lines=())[0]
    ocr = fake_ocr()
    result = improved.run_improved(empty_panel, evidence_id="e", sha256="s", ocr=ocr, thresholds=LOW,
                                   screen_region=np.array(PANEL, dtype=np.float32))
    assert (result.data["quality_status"], result.data["quality_issues"]) == ("needs_recapture", ["blank"])
    assert ocr.calls == [], "空白的螢幕不讀字"


def test_blank_is_decided_by_the_image_not_by_ocr_reading_nothing():
    """
    組長 10/11 第 4 點：空白要依影像內容判斷，不能因為 OCR 沒讀到字就判 blank。
    螢幕上有字（影像裡有像字的形狀、亮度範圍大），即使 OCR 一個字都沒讀到，也不能判成 blank。
    """
    result = improved.run_improved(panel_photo()[0], evidence_id="e", sha256="s", ocr=fake_ocr([]), thresholds=LOW,
                                   screen_region=np.array(PANEL, dtype=np.float32))
    assert "blank" not in result.data["quality_issues"]
    assert result.data["alarm_code"] is None and result.data["readings"] == []


def test_blurred_screen_with_no_text_shapes_is_blur_not_blank():
    """模糊到看不出字形的螢幕：亮度範圍還在（有內容），要判 blur，不能判 blank（避免把模糊當空白）。"""
    blurred = cv2.GaussianBlur(panel_photo()[0], (61, 61), 0)
    found = screen.screen_from_region(blurred, np.array(PANEL, dtype=np.float32))
    result = improved.run_improved(blurred, evidence_id="e", sha256="s", ocr=fake_ocr(), thresholds=LOW,
                                   screen_region=np.array(PANEL, dtype=np.float32))
    assert found.text_marks == 0, "這張要測的是「看不出字形」的情況"
    assert result.data["quality_issues"] == ["blur"]


def test_framing_an_empty_wall_does_not_produce_values():
    """框到沒有字的牆壁：不能讀出值（也不能因為量不到字高就把圖放大到爆記憶體）。"""
    photo = panel_photo()[0]
    wall = np.array([[20, 20], [300, 20], [300, 220], [20, 220]], dtype=np.float32)
    result = improved.run_improved(photo, evidence_id="e", sha256="s", ocr=fake_ocr([]), thresholds=LOW,
                                   screen_region=wall)
    assert result.data["quality_status"] != "readable"
    assert result.data["alarm_code"] is None and result.data["readings"] == []


# ===========================================================================
# 三、API：可選的 screen_region、每次一筆紀錄、座標與權限檢查
# ===========================================================================

def test_ocr_without_body_still_finds_the_screen_automatically(monkeypatch):
    """舊的呼叫方式（沒有 body）完全不受影響。"""
    use_ocr(monkeypatch, fake_ocr())
    _, envelope = upload_and_ocr(login("supervisor_a"), panel_photo()[0])
    assert envelope["data"]["screen_source"] == "auto"


def test_manual_rerun_adds_a_new_ocr_record_and_keeps_the_first(monkeypatch):
    use_ocr(monkeypatch, fake_ocr())
    browser = login("supervisor_a")
    evidence_id, first = upload_and_ocr(browser, panel_photo()[0])

    response = browser.post(ocr_url(evidence_id), json={"screen_region": PANEL})
    assert response.status_code == 200, response.text
    envelope = response.json()
    assert envelope["data"]["screen_source"] == "manual" and envelope["data"]["screen_region"] == PANEL
    assert "screen-manual" in envelope["model_version"]

    runs = evidence_store.load_record(evidence_id)["ocr_results"]
    assert len(runs) == 2, "每次重跑另外留一筆"
    assert runs[0]["data"]["screen_source"] == "auto", "第一次的結果不被蓋掉"
    assert runs[1]["details"]["screen_source"] == "manual"
    assert runs[1]["details"]["manual_region"]["requested_by"] == "supervisor_a"
    got = browser.get(f"/api/v1/evidence/{evidence_id}").json()["data"]
    assert got["screen_source"] == "manual", "查詢回傳最新一次（人工框選）的結果"


@pytest.mark.parametrize("region, code", [
    ([[320, 240], [960, 240], [960, 600]], "INVALID_REQUEST"),                      # 只有 3 個點
    ([[320, 240, 1], [960, 240], [960, 600], [320, 600]], "INVALID_REQUEST"),      # 一個點有 3 個數
    ([[320, 240], [5000, 240], [960, 600], [320, 600]], "INVALID_SCREEN_REGION"),    # 超出圖片
    ([[320, 240], [640, 240], [960, 240], [640, 600]], "INVALID_SCREEN_REGION"),     # 三點一直線
])
def test_bad_regions_are_refused_and_nothing_is_saved(monkeypatch, region, code):
    use_ocr(monkeypatch, fake_ocr())
    browser = login("supervisor_a")
    evidence_id, _ = upload_and_ocr(browser, panel_photo()[0])

    response = browser.post(ocr_url(evidence_id), json={"screen_region": region})
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == code
    assert len(evidence_store.load_record(evidence_id)["ocr_results"]) == 1, "被擋下的請求不能留紀錄"


def test_invalid_region_error_says_what_is_wrong(monkeypatch):
    use_ocr(monkeypatch, fake_ocr())
    browser = login("supervisor_a")
    evidence_id, _ = upload_and_ocr(browser, panel_photo()[0])
    error = browser.post(ocr_url(evidence_id), json={"screen_region": [[0, 0], [5000, 0], [5000, 10], [0, 10]]}
                         ).json()["error"]
    assert error["details"] == {"reason": "outside_image", "width": 1280, "height": 960}


@pytest.mark.parametrize("account_id, status", [("technician_a", 403), ("auditor", 403), ("reporter_b", 404)])
def test_framing_needs_the_same_permission_as_ocr(monkeypatch, account_id, status):
    """權限先檢查：沒權限的人連座標對不對都不會被告知（座標錯也一樣回 403／404）。"""
    use_ocr(monkeypatch, fake_ocr())
    evidence_id, _ = upload_and_ocr(login("supervisor_a"), panel_photo()[0])
    response = login(account_id).post(ocr_url(evidence_id), json={"screen_region": [[0, 0], [1, 0], [1, 1], [0, 1]]})
    assert response.status_code == status


BAD_FORMATS = [
    [[320, 240], [960, 240], [960, 600]],                   # 點數不對
    [[320, 240], ["x", 240], [960, 600], [320, 600]],       # 座標不是數字
    [[320, 240, 1], [960, 240], [960, 600], [320, 600]],    # 一個點有 3 個數
    "not-a-list",                                           # 根本不是點的清單
]


@pytest.mark.parametrize("account_id, status", [("technician_a", 403), ("auditor", 403), ("reporter_b", 404)])
@pytest.mark.parametrize("region", BAD_FORMATS)
def test_permission_is_checked_before_the_region_format(monkeypatch, account_id, status, region):
    """
    組長 10/11（#80 複查）：先檢查角色、案件與上傳者權限，再驗證框選座標。
    沒權限的人傳錯誤點數或非數字座標，仍回 403（角色不能辨識）／404（看不到案件），不能先回 400，
    也不能留下 OCR 紀錄。
    """
    use_ocr(monkeypatch, fake_ocr())
    evidence_id, _ = upload_and_ocr(login("supervisor_a"), panel_photo()[0])
    response = login(account_id).post(ocr_url(evidence_id), json={"screen_region": region})
    assert response.status_code == status, response.text
    assert len(evidence_store.load_record(evidence_id)["ocr_results"]) == 1


@pytest.mark.parametrize("region", BAD_FORMATS)
def test_bad_format_from_someone_allowed_is_still_400(monkeypatch, region):
    """有權限但格式錯誤：維持 400 INVALID_REQUEST，不留紀錄。"""
    use_ocr(monkeypatch, fake_ocr())
    browser = login("supervisor_a")
    evidence_id, _ = upload_and_ocr(browser, panel_photo()[0])
    response = browser.post(ocr_url(evidence_id), json={"screen_region": region})
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert len(evidence_store.load_record(evidence_id)["ocr_results"]) == 1


def test_uploader_can_frame_their_own_photo(monkeypatch):
    use_ocr(monkeypatch, fake_ocr())
    browser = login("reporter_a")
    evidence_id, _ = upload_and_ocr(browser, panel_photo()[0])
    assert browser.post(ocr_url(evidence_id), json={"screen_region": PANEL}).status_code == 200


def test_golden_case_mock_cannot_be_framed():
    """Golden Case 假資料是固定的結果，不能拿來做人工框選（不能讓假資料看起來像真的重新辨識過）。"""
    from app.modules.evidence_ocr.router import MOCK_EVIDENCE_ID
    response = login("supervisor_a").post(ocr_url(MOCK_EVIDENCE_ID), json={"screen_region": PANEL})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "SCREEN_REGION_NOT_SUPPORTED"


# ===========================================================================
# 四、畫面：覆核頁可以框選；找不到螢幕時主動提示
# ===========================================================================

def test_detail_page_offers_framing_to_people_who_can_run_ocr(monkeypatch):
    use_ocr(monkeypatch, fake_ocr())
    evidence_id, _ = upload_and_ocr(login("supervisor_a"), panel_photo()[0])
    page = login("supervisor_a").get(f"/demo/evidence/{evidence_id}").text
    # 比對按鈕本身（屬性後面接著 >）；頁面的 JavaScript 裡本來就有 [data-m2-manual-screen] 這個選擇器字串
    assert "data-m2-manual-screen>" in page and '"manualScreenUrl"' in page
    assert "data-m2-manual-screen>" not in login("auditor").get(f"/demo/evidence/{evidence_id}").text


def test_screen_not_found_suggests_framing_by_hand(monkeypatch):
    """自動找不到螢幕（quality-v4 的 screen_not_found）：重拍建議標「完整框入」，並提示可以手動框出螢幕。"""
    use_ocr(monkeypatch, fake_ocr())
    monkeypatch.setattr(screen, "find_screen", lambda _pixels: screen.ScreenResult(None, 0, 0.0, 0))
    browser = login("supervisor_a")
    evidence_id, envelope = upload_and_ocr(browser, panel_photo()[0])
    assert envelope["data"]["quality_issues"] == ["screen_not_found"]

    page = browser.get(f"/demo/evidence/{evidence_id}").text
    assert 'data-m2-recapture-step="frame" data-needed="true"' in page
    assert "手動框出螢幕" in page


def test_detail_page_says_the_screen_was_framed_by_hand(monkeypatch):
    use_ocr(monkeypatch, fake_ocr())
    browser = login("supervisor_a")
    evidence_id, _ = upload_and_ocr(browser, panel_photo()[0])
    browser.post(ocr_url(evidence_id), json={"screen_region": PANEL})
    assert "螢幕範圍：人工框選（主管 A）" in browser.get(f"/demo/evidence/{evidence_id}").text


# ===========================================================================
# 五、評估：人工框選的成績另外列
# ===========================================================================

def test_manual_screen_method_uses_the_labelled_screen_and_falls_back_to_auto(monkeypatch):
    """評估用標註的螢幕四個角當「人工框」；沒有標螢幕的照片（例如非設備）照常自動找。"""
    seen = []

    def fake_run(pixels, **kwargs):
        seen.append(kwargs.get("screen_region"))
        return improved.ImprovedResult(data={"screen_source": "manual" if kwargs.get("screen_region") is not None
                                             else "auto"}, status="success", confidence=None,
                                       model_version="m", processing_ms=1)

    monkeypatch.setattr(improved, "run_improved", fake_run)
    pixels = np.zeros((960, 1280, 3), np.uint8)
    runner = evaluation.METHODS["improved_manual_screen"]
    with_screen = evaluation.call_runner(runner, pixels, {"ground_truth": {"screen_region": PANEL}})
    without = evaluation.call_runner(runner, pixels, {"ground_truth": {"screen_region": None}})
    assert seen[0].tolist() == PANEL and seen[1] is None
    assert (with_screen.data["screen_source"], without.data["screen_source"]) == ("manual", "auto")


def test_manual_screen_method_uses_the_same_check_as_the_api(monkeypatch):
    """
    標註的四個角如果 API 會擋下（例如三點在一直線上），使用者在畫面上也送不出這個框，評估就照常自動找螢幕。
    （validation NEG-018 以前因為排序方法錯誤被誤擋、甚至除以零；排序修好後它是合法的框，見上面的四點排序測試。）
    """
    seen = []

    def fake_run(pixels, **kwargs):
        seen.append(kwargs.get("screen_region"))
        return improved.ImprovedResult(data={}, status="success", confidence=None, model_version="m", processing_ms=1)

    monkeypatch.setattr(improved, "run_improved", fake_run)
    collinear = [[320, 240], [640, 240], [960, 240], [640, 600]]
    evaluation.call_runner(evaluation.METHODS["improved_manual_screen"], np.zeros((960, 1280, 3), np.uint8),
                           {"ground_truth": {"screen_region": collinear}})
    assert seen == [None]


def test_manual_screen_fallbacks_are_listed_not_counted_as_manual_success():
    """
    組長 10/11：人工框選失敗、改用自動找螢幕的照片要明確標示，不能當成人工框選成功。
    標註有螢幕、但輸出的 screen_source 不是 manual 的，列進 manual_screen_fallbacks；標註沒有螢幕的不算（本來就不框）。
    """
    rows = [{"image_id": "A", "ground_truth": {"screen_region": PANEL}},
            {"image_id": "B", "ground_truth": {"screen_region": PANEL}},
            {"image_id": "C", "ground_truth": {"screen_region": None}}]
    def output(source):
        return evaluation.MethodOutput(data={"screen_source": source}, status="success", processing_ms=1,
                                       model_version="m", warnings=[])
    outputs = {"A": output("manual"), "B": output("auto"), "C": output("auto")}
    assert evaluation.manual_screen_fallbacks(rows, outputs) == ["B"]


def test_report_lists_the_manual_screen_fallbacks():
    report = {"split": "development", "images": 0, "run": {"finished_at": "t", "platform": "p", "engine": "e",
              "thresholds": {"alarm_code": 0, "reading": 0, "version": "v"}},
              "methods": {"improved_manual_screen": {"metrics": None, "manual_screen_fallbacks": ["M2-NEG-018"]}}}
    text = evaluation.manual_fallback_note(report)
    assert "M2-NEG-018" in text and "不算人工框選成功" in text
def test_report_lists_manual_screen_as_its_own_column_and_says_it_is_not_the_model_score():
    assert evaluation.METHOD_LABELS["improved_manual_screen"] == "改良版（人工框選螢幕）"
    report = {"split": "development", "images": 0, "run": {"finished_at": "t", "platform": "p", "engine": "e",
              "thresholds": {"alarm_code": 0, "reading": 0, "version": "v"}}, "methods": {}}
    assert "人工框選螢幕的成績另外列" in evaluation.markdown_report(report)
