"""
改良版的影像處理：找螢幕（screen.py）、品質檢查（quality.py）、前處理（preprocess.py）。
照片都是測試裡現做的假面板（m2_images.panel_photo），不讀資料集，也不需要 Tesseract。

    pytest app/modules/evidence_ocr/tests/test_screen_quality.py -q
"""

import cv2
import numpy as np
import pytest

from app.modules.evidence_ocr import preprocess, quality, screen
from app.modules.evidence_ocr.tests.m2_images import panel_photo, with_glare_band

SKEWED = [[300, 200], [1000, 280], [980, 620], [320, 760]]


# ---------- 找螢幕 ----------

@pytest.mark.parametrize("corners", [None, SKEWED], ids=["正面", "斜拍"])
def test_finds_the_panel_quad(corners):
    photo, truth = panel_photo(corners)
    found = screen.find_screen(photo)
    assert found.quad is not None
    assert screen.polygon_iou(found.quad, truth) > 0.9
    assert found.text_marks >= screen.MIN_TEXT_MARKS


def test_plain_wall_has_no_screen():
    found = screen.find_screen(np.full((600, 800, 3), 190, np.uint8))
    assert found.quad is None


def test_corners_are_ordered_top_left_first():
    shuffled = np.float32([[10, 90], [100, 0], [0, 0], [110, 100]])
    assert screen.order_corners(shuffled).tolist() == [[0, 0], [100, 0], [110, 100], [10, 90]]


def test_screen_region_is_clipped_inside_the_image():
    assert screen.clip_quad(np.float32([[-5, -2], [105.4, 0], [120, 60], [0, 70]]), 100, 50) == \
        [[0, 0], [100, 0], [100, 50], [0, 50]]


def test_boxes_map_back_to_the_original_photo():
    """轉正後的框，用反矩陣映回原圖，要框在原圖上同一個地方（TODO.md：框映回原圖座標）。"""
    quad = np.float32([[100, 50], [500, 80], [480, 380], [120, 300]])
    matrix = screen.perspective_matrix(quad, 400, 300)
    box = screen.map_box_to_original([0, 0, 400, 300], np.linalg.inv(matrix), 640, 480)
    x, y, w, h = cv2.boundingRect(quad.astype(np.int32))
    assert abs(box[0] - x) <= 1 and abs(box[1] - y) <= 1 and abs(box[2] - (x + w)) <= 2 and abs(box[3] - (y + h)) <= 2


def test_mapped_box_never_leaves_the_image():
    inverse = np.linalg.inv(screen.perspective_matrix(np.float32([[0, 0], [10, 0], [10, 10], [0, 10]]), 100, 100))
    box = screen.map_box_to_original([-50, -50, 500, 500], inverse, 10, 10)
    assert box == [0, 0, 10, 10]


# ---------- 品質：用真的影像量 ----------

def test_blank_screen_is_rejected_before_ocr():
    metrics = quality.measure(np.full((360, 640, 3), 15, np.uint8), screen.find_screen(np.full((360, 640, 3), 15, np.uint8)))
    report = quality.precheck(metrics)
    assert (report.status, report.issues) == ("needs_recapture", ["blank"])
    assert report.advice == [quality.ADVICE["blank"]]


def test_blurred_photo_is_rejected_before_ocr():
    photo = cv2.GaussianBlur(panel_photo()[0], (0, 0), 6)
    report = quality.precheck(quality.measure(photo, screen.find_screen(photo)))
    assert (report.status, report.issues) == ("needs_recapture", ["blur"])


def test_sharp_panel_passes_precheck_and_reports_skew():
    photo, _ = panel_photo(SKEWED)
    metrics = quality.measure(photo, screen.find_screen(photo))
    assert quality.precheck(metrics) is None
    report = quality.final_check(metrics, anchor_words=3)
    assert report.status == "readable" and report.issues == ["skew"]
    assert report.advice == [quality.NOTICE["skew"]], "可讀照片只提醒，不要求重拍"


def test_text_cut_by_the_photo_edge_is_cropped():
    photo, _ = panel_photo([[1050, 240], [1690, 240], [1690, 600], [1050, 600]])
    metrics = quality.measure(photo, screen.find_screen(photo))
    assert "right" in metrics.touches_border and metrics.cut_text_sides == ["right"]
    report = quality.final_check(metrics, anchor_words=2)
    assert (report.status, report.issues) == ("needs_recapture", ["cropped"])


# ---------- 品質：判斷規則（直接給數字）----------

def metrics_with(**values) -> quality.QualityMetrics:
    base = dict(whole_std=50.0, whole_sharpness=0.9, screen_found=True, screen_contrast=120.0, screen_mean=60.0,
                screen_sharpness=0.9,
                glare_ratio=0.0, side_ratio=1.0, char_height=30.0, text_marks=50)
    return quality.QualityMetrics(**(base | values))


def test_overexposed_screen_is_rejected():
    report = quality.precheck(metrics_with(screen_contrast=4.0, screen_mean=235.0))
    assert (report.status, report.issues) == ("needs_recapture", ["overexposed"])


def test_no_screen_found_asks_for_recapture_with_reason():
    """
    自動找不到螢幕 → needs_recapture，原因寫 screen_not_found，並給重拍建議（組長 10/10）。
    找不到螢幕不代表一定不是設備（可能拍太斜、太遠、被裁切），所以不判 unrelated；
    確定非設備（找得到畫面但讀不到設備關鍵字、字又少）才判 unrelated，見下一個測試。
    """
    report = quality.precheck(metrics_with(screen_found=False, whole_std=45.0))
    assert (report.status, report.issues) == ("needs_recapture", ["screen_not_found"])
    assert report.advice == [quality.ADVICE["screen_not_found"]]


@pytest.mark.parametrize("marks, status", [(10, "unrelated"), (40, "needs_recapture")])
def test_no_equipment_words_means_unrelated_or_recapture(marks, status):
    """讀不到 ALARM／SAT／RAT／OAD：像字的區塊少 → 非設備畫面；很多 → 有畫面但讀不出來，請重拍。"""
    assert quality.final_check(metrics_with(text_marks=marks), anchor_words=0).status == status


def test_large_glare_is_rejected_small_glare_only_warns():
    assert quality.final_check(metrics_with(glare_ratio=0.2), anchor_words=3).issues == ["glare"]
    assert quality.final_check(metrics_with(glare_ratio=0.2), anchor_words=3).status == "needs_recapture"
    small = quality.final_check(metrics_with(glare_ratio=0.02), anchor_words=3)
    assert (small.status, small.issues) == ("readable", ["glare"])


def test_tiny_text_and_extreme_skew_ask_for_recapture():
    report = quality.final_check(metrics_with(char_height=6.0, side_ratio=0.2), anchor_words=2)
    assert report.status == "needs_recapture" and set(report.issues) == {"too_small", "skew"}
    assert set(report.issues) <= {"blur", "glare", "overexposed", "skew", "cropped", "too_small", "blank"}, \
        "只能用契約第 4.2 節的白名單"


# ---------- 前處理 ----------

def test_noise_estimate_tracks_added_noise():
    flat = np.full((300, 300), 128, np.uint8)
    assert preprocess.estimate_noise_sigma(flat) < 0.5
    noisy = np.clip(flat + np.random.default_rng(0).normal(0, 10, flat.shape), 0, 255).astype(np.uint8)
    assert 7 < preprocess.estimate_noise_sigma(noisy) < 13


def test_rectify_scales_text_and_keeps_a_way_back():
    photo, truth = panel_photo(SKEWED)
    found = screen.find_screen(photo)
    rectified = preprocess.rectify(photo, found.quad, found.char_height)
    assert rectified.image.ndim == 2, "給 Tesseract 的是灰階圖"
    assert rectified.params["target_char_height"] == preprocess.TARGET_CHAR_HEIGHT
    # 轉正圖（不含補邊）的左上角，映回原圖要在面板左上角附近
    corner = screen.map_box_to_original([0, 0, 1, 1], rectified.inverse, 1280, 960)
    assert abs(corner[0] - truth[0][0]) < 25 and abs(corner[1] - truth[0][1]) < 25


def test_channel_with_clearer_text_is_chosen():
    """紅字深藍底：一般灰階分不太開，最亮通道（紅色很亮）分得比較開，要選它。"""
    image = np.full((200, 400, 3), (90, 20, 10), np.uint8)
    cv2.putText(image, "ALARM E07", (20, 120), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 230), 4)
    _, name = preprocess._pick_gray_channel(image)
    assert name == "max_channel"


# ---------- 組長 10/9：模糊改成量「自動找到的螢幕區域」 ----------
# validation 的 PHONE-018（可讀）被誤判模糊：前景一大片失焦，整張照片的銳利度被拉低，但螢幕本身是清楚的。
# 門檻只用 development 定（不看 PHONE-018 的數字）。

def sharp_screen_blurred_foreground() -> np.ndarray:
    """小螢幕清楚、房間偏暗，左半邊是很近、失焦的牆面（像 PHONE-018）。"""
    photo, _ = panel_photo([[900, 500], [1180, 500], [1180, 660], [900, 660]])
    photo = (photo * 0.5).astype(np.uint8)
    wall = np.zeros_like(photo)
    cv2.rectangle(wall, (0, 0), (620, 960), (235, 235, 235), -1)
    cv2.rectangle(wall, (200, 100), (420, 860), (120, 120, 120), -1)
    wall = cv2.GaussianBlur(wall, (0, 0), 25)
    left = (np.arange(1280) < 640).astype(np.float32)[None, :].repeat(960, 0)
    mask = cv2.GaussianBlur(left, (0, 0), 15)[..., None]
    return (photo * (1 - mask) + wall * mask).astype(np.uint8)


def blurred_screen_sharp_background() -> np.ndarray:
    """螢幕糊掉（失焦），但背景有很多清楚的小方塊。"""
    photo, corners = panel_photo()
    background = photo.copy()
    rng = np.random.default_rng(3)
    for y in range(0, 960, 60):
        for x in range(0, 1280, 60):
            if rng.random() < 0.5:
                cv2.rectangle(background, (x, y), (x + 20, y + 20), (40, 40, 40), -1)
    inside = np.zeros((960, 1280), np.uint8)
    cv2.fillPoly(inside, [corners.astype(np.int32)], 255)
    return np.where(inside[..., None] > 0, cv2.GaussianBlur(photo, (0, 0), 5), background).astype(np.uint8)


def test_sharp_screen_with_blurred_foreground_is_not_blur():
    photo = sharp_screen_blurred_foreground()
    metrics = quality.measure(photo, screen.find_screen(photo))
    assert metrics.screen_found
    report = quality.precheck(metrics)
    assert report is None or "blur" not in report.issues, "螢幕本身清楚，前景失焦不算模糊"


def test_blurred_screen_with_sharp_background_is_blur():
    photo = blurred_screen_sharp_background()
    metrics = quality.measure(photo, screen.find_screen(photo))
    assert metrics.screen_found
    # quality-v5：螢幕銳利度落在「可能模糊」（0.40～0.56）時先讀字，讀不到設備關鍵字才判模糊
    assert quality.precheck(metrics) is None and quality.maybe_blurred(metrics), "背景清楚不代表螢幕清楚"
    report = quality.final_check(metrics, anchor_words=0, near_anchor_words=0)
    assert report.status == "needs_recapture" and report.issues == ["blur"]


def test_maybe_blurred_screen_is_readable_when_equipment_words_are_read():
    """quality-v5：可能模糊、但讀到 3 種以上設備關鍵字（允許差一個字母）→ 可讀，標 blur 提醒人工對照原圖。"""
    photo = blurred_screen_sharp_background()
    metrics = quality.measure(photo, screen.find_screen(photo))
    report = quality.final_check(metrics, anchor_words=1, near_anchor_words=3)
    assert report.status == "readable" and "blur" in report.issues
    assert quality.final_check(metrics, anchor_words=1, near_anchor_words=2).issues[0] == "blur"


def test_very_blurred_screen_is_still_rejected_before_ocr():
    """銳利度低於 SCREEN_BLUR_HARD_MIN_SHARPNESS 的螢幕，照舊在讀字前擋下。"""
    metrics = quality.QualityMetrics(whole_std=50.0, whole_sharpness=0.9, screen_found=True,
                                     screen_sharpness=quality.SCREEN_BLUR_HARD_MIN_SHARPNESS - 0.01,
                                     screen_contrast=100.0, screen_mean=80.0)
    report = quality.precheck(metrics)
    assert report is not None and report.issues == ["blur"]


def test_screen_sharpness_ignores_flat_background():
    """合成畫面底色很平（大部分像素同一個亮度）：銳利度不能因為亮度範圍趨近 0 而爆掉。"""
    photo, _ = panel_photo()
    metrics = quality.measure(photo, screen.find_screen(photo))
    assert 0 < metrics.screen_sharpness <= 2


# ---------- 讀字前的平場校正：反光、亮度不均的螢幕才做（開發組 PHONE-008） ----------
# PHONE-008 的框是對的，但螢幕上有一大片窗戶反光，Tesseract 一個關鍵字都讀不到。
# 平場校正每張都做會讓亮度本來就平的照片變差（開發組 PHONE-007、010），所以只在「背景起伏」大的時候做。

def _dark_screen_with_text(height: int = 400, width: int = 800) -> np.ndarray:
    """深色底、亮色字的灰階螢幕（亮度均勻），字大約 30 像素高。"""
    image = np.full((height, width), 60, np.uint8)
    for row in range(4):
        cv2.putText(image, "SAT 12.8 C  OAD 35 %", (30, 80 + row * 90), cv2.FONT_HERSHEY_SIMPLEX, 1.2, 200, 3)
    return image


def test_background_unevenness_is_small_for_an_even_screen():
    assert preprocess.background_unevenness(_dark_screen_with_text()) < preprocess.FLAT_FIELD_UNEVEN_LIMIT


def test_background_unevenness_is_large_under_a_glare_band():
    """左邊暗、右邊被反光蓋亮：背景的明暗差跟字和底色的差差不多，要判成不均。"""
    image = _dark_screen_with_text().astype(np.float32)
    glare = np.linspace(0, 130, image.shape[1], dtype=np.float32)[None, :]
    uneven = np.clip(image + glare, 0, 255).astype(np.uint8)
    assert preprocess.background_unevenness(uneven) > preprocess.FLAT_FIELD_UNEVEN_LIMIT


def test_rectify_flattens_only_screens_with_glare():
    photo, _ = panel_photo()
    found = screen.find_screen(photo)
    assert preprocess.rectify(photo, found.quad, found.char_height).params["flat_field"] is False

    # 大片反光（寬 200 像素、橫過螢幕中間），像 PHONE-008 的窗戶反光。
    # 預設 60 像素寬的細反光帶比 σ（120 像素）窄，會被模糊抹平、量不出起伏，那種情況本來就不是平場校正要處理的。
    glared = with_glare_band(photo, offset=640, width=200)
    found = screen.find_screen(glared)
    rectified = preprocess.rectify(glared, found.quad, found.char_height)
    assert rectified.params["flat_field"] is True
    assert rectified.params["unevenness"] > preprocess.FLAT_FIELD_UNEVEN_LIMIT
    # 做完之後背景要變平：再量一次背景起伏，要低於門檻
    assert preprocess.background_unevenness(rectified.image) < preprocess.FLAT_FIELD_UNEVEN_LIMIT
