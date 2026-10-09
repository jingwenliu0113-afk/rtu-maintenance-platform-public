"""
改良版的影像處理：找螢幕（screen.py）、品質檢查（quality.py）、前處理（preprocess.py）。
照片都是測試裡現做的假面板（m2_images.panel_photo），不讀資料集，也不需要 Tesseract。

    pytest app/modules/evidence_ocr/tests/test_screen_quality.py -q
"""

import cv2
import numpy as np
import pytest

from app.modules.evidence_ocr import preprocess, quality, screen
from app.modules.evidence_ocr.tests.m2_images import panel_photo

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
                glare_ratio=0.0, side_ratio=1.0, char_height=30.0, text_marks=50)
    return quality.QualityMetrics(**(base | values))


def test_overexposed_screen_is_rejected():
    report = quality.precheck(metrics_with(screen_contrast=4.0, screen_mean=235.0))
    assert (report.status, report.issues) == ("needs_recapture", ["overexposed"])


def test_no_screen_in_a_busy_photo_is_unrelated():
    report = quality.precheck(metrics_with(screen_found=False, whole_std=45.0))
    assert (report.status, report.issues) == ("unrelated", [])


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
