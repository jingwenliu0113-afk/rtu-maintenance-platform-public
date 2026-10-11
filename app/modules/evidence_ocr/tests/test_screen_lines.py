"""
找螢幕第二版（screen-v2）：用直線組成候選四邊形（screen_lines.py），再用「轉正後文字是否端正」挑選（screen.py）。
照片都是測試裡現做的假面板（m2_images），不讀資料集，也不需要 Tesseract。

    pytest app/modules/evidence_ocr/tests/test_screen_lines.py -q
"""

import math

import cv2
import numpy as np
import pytest

from app.modules.evidence_ocr import quality, screen, screen_lines
from app.modules.evidence_ocr.tests.m2_images import panel_image, panel_photo, with_dark_stand, with_glare_band

SKEWED = [[300, 220], [980, 250], [960, 640], [320, 690]]


def edge_angle_error(found: np.ndarray, truth: np.ndarray) -> float:
    """四條邊跟答案對應邊的方向差（度），取最大的。轉正後字會不會變斜，就看這個。"""
    def angles(quad):
        edges = np.roll(quad, -1, axis=0) - quad
        return np.degrees(np.arctan2(edges[:, 1], edges[:, 0])) % 180
    diff = np.abs(angles(found) - angles(truth))
    return float(np.max(np.minimum(diff, 180 - diff)))


# ---------- 直線：合併線段、邊的支撐度、四條直線組成四邊形 ----------

def test_collinear_segments_merge_into_one_line():
    """同一條直線上斷成兩段的線段合併成一條；平行但相距 20 像素的另一條線段是另一條直線。"""
    segments = np.float32([[10, 50, 60, 50], [80, 51, 150, 51], [10, 70, 150, 70]])
    lines = screen_lines.merge_segments(segments)
    assert len(lines) == 2
    merged = max(lines, key=lambda line: len(line.segments))
    assert len(merged.segments) == 2
    assert merged.support == pytest.approx(50 + 70, abs=0.5)
    assert min(merged.angle, 180 - merged.angle) < 1.0


def test_edge_support_counts_only_the_covered_length():
    """一條直線上，線段蓋住 0～40 和 60～100：整段 0～100 的覆蓋比例是 0.8，中間 40～60 是 0。"""
    line = screen_lines.merge_segments(np.float32([[0, 0, 40, 0], [60, 0, 100, 0]]))[0]
    start, end = np.float64([[0, 0], [40, 0]]), np.float64([[100, 0], [60, 0]])
    assert line.coverage(start, end) == pytest.approx([0.8, 0.0], abs=0.01)


def test_four_lines_make_the_expected_quad():
    """長方形的四條邊（各自完整）組成一個四邊形，四個角就是長方形的角，順序是左上、右上、右下、左下。"""
    top, bottom = screen_lines.merge_segments(np.float32([[100, 100, 500, 100], [100, 400, 500, 400]]))
    left, right = screen_lines.merge_segments(np.float32([[100, 100, 100, 400], [500, 100, 500, 400]]))
    found = screen_lines.quads_from_lines([top, bottom], [left, right], image_size=(640, 480),
                                          min_area=1000, min_support=0.5)
    assert len(found) == 1
    assert found[0].support == pytest.approx(1.0, abs=0.01)
    assert np.allclose(found[0].quad, [[100, 100], [500, 100], [500, 400], [100, 400]], atol=0.5)


def test_quad_needs_every_edge_supported():
    """其中一條邊只有 20% 被真的線段蓋住（那條邊其實是別的東西的線），就不算候選。"""
    top, bottom = screen_lines.merge_segments(np.float32([[100, 100, 500, 100], [100, 400, 500, 400]]))
    left = screen_lines.merge_segments(np.float32([[100, 100, 100, 400]]))[0]
    weak_right = screen_lines.merge_segments(np.float32([[500, 100, 500, 160]]))[0]
    found = screen_lines.quads_from_lines([top, bottom], [left, weak_right], image_size=(640, 480),
                                          min_area=1000, min_support=0.5)
    assert found == []


def test_photo_border_counts_as_a_fully_supported_line():
    """螢幕超出照片時，照片的邊緣當成一條完整的邊（開發組 PHONE-004：螢幕右邊在照片外面）。"""
    border = screen_lines.border_line((0, 0), (0, 300))
    assert border.support == pytest.approx(300)
    assert border.coverage(np.float64([[0, 50]]), np.float64([[0, 250]])) == pytest.approx([1.0])


# ---------- 文字幾何：平場校正、文字行傾斜角、字的剪切角 ----------

def test_upright_panel_has_level_rows_and_upright_characters():
    geometry = screen.measure_text_geometry(cv2.cvtColor(panel_image(), cv2.COLOR_BGR2GRAY))
    assert geometry.count >= screen.MIN_TEXT_MARKS
    assert abs(geometry.tilt) < 1.0 and abs(geometry.shear) < 1.0
    assert geometry.touching == 0


def test_shear_measures_italic_characters():
    """把面板水平剪切 15 度（上面往右偏，像斜體）：量到的剪切角約 +15 度，文字行仍然是水平的。"""
    gray = cv2.cvtColor(panel_image(), cv2.COLOR_BGR2GRAY)
    shift = math.tan(math.radians(15))
    matrix = np.float32([[1, -shift, shift * gray.shape[0]], [0, 1, 0]])
    sheared = cv2.warpAffine(gray, matrix, (gray.shape[1] + 100, gray.shape[0]), borderValue=int(np.median(gray)))
    geometry = screen.measure_text_geometry(sheared)
    assert geometry.shear == pytest.approx(15, abs=3)
    assert abs(geometry.tilt) < 1.0


def test_tilt_measures_slanted_rows():
    """把面板順時針轉 5 度（文字行往右下斜）：量到的傾斜角約 +5 度。"""
    gray = cv2.cvtColor(panel_image(), cv2.COLOR_BGR2GRAY)
    matrix = cv2.getRotationMatrix2D((gray.shape[1] / 2, gray.shape[0] / 2), -5, 1.0)
    rotated = cv2.warpAffine(gray, matrix, (gray.shape[1], gray.shape[0]), borderValue=int(np.median(gray)))
    assert screen.measure_text_geometry(rotated).tilt == pytest.approx(5, abs=1.5)


def test_flat_field_finds_text_under_glare():
    """一條反光亮帶蓋過面板：直接黑白化時亮帶裡的字會不見；先做平場校正（減掉背景亮度）就找得回來。"""
    photo, _ = panel_photo([[0, 0], [640, 0], [640, 360], [0, 360]], size=(640, 360))
    gray = cv2.cvtColor(with_glare_band(photo, offset=150, slope=0.8, width=60), cv2.COLOR_BGR2GRAY)
    assert screen.count_text_marks(screen.flat_field(gray)).count > screen.count_text_marks(gray).count


# ---------- 找螢幕：舊方法失敗的兩種照片 ----------

@pytest.mark.parametrize("make", [lambda photo, corners: with_glare_band(photo),
                                  lambda photo, corners: with_dark_stand(photo, corners)],
                         ids=["斜的反光帶", "下面連著深色支架"])
def test_finds_the_whole_panel_with_straight_edges(make):
    """
    screen-v1 在這兩種照片上會挑到「一條邊斜切過螢幕」或「把支架包進去」的四邊形（IoU 約 0.65、邊的方向差 5～41 度），
    轉正後字變斜體；screen-v2 要找到整個面板，四條邊的方向都對。
    """
    photo, truth = panel_photo(SKEWED)
    found = screen.find_screen(make(photo, truth))
    assert found.quad is not None
    assert screen.polygon_iou(found.quad, truth) > 0.9
    assert edge_angle_error(found.quad, truth) < 2.0


def test_screen_version_is_v2():
    assert screen.SCREEN_VERSION == "screen-v2"


# ---------- 跟品質檢查的分工、候選數量上限 ----------

def test_result_keeps_the_screen_v1_region():
    """screen-v2 換了四邊形時，結果裡仍然帶著 screen-v1 找到的區域（品質檢查在那裡量，見 quality.measure）。"""
    photo, truth = panel_photo(SKEWED)
    found = screen.find_screen(with_glare_band(photo))
    assert found.seed is not None and found.seed.quad is not None
    assert screen.polygon_iou(found.seed.quad, truth) < 0.9          # screen-v1 的四邊形有一條邊斜切過面板
    assert screen.polygon_iou(found.quad, truth) > 0.9


def test_quality_is_measured_on_the_screen_v1_region():
    """
    品質門檻（模糊、反光、過曝、傾斜）是用 screen-v1 的區域在開發組定的，所以品質一律在 screen-v1 的區域上量；
    screen-v2 的四邊形只用在轉正和讀字。這裡給兩個不一樣的四邊形，量到的對邊長度比要是 seed 那個的。
    """
    photo, _ = panel_photo(SKEWED)
    seed = screen.ScreenResult(quad=np.float32(SKEWED), text_marks=30, char_height=20.0, candidates=1)
    upright = np.float32([[320, 240], [960, 240], [960, 600], [320, 600]])
    found = screen.ScreenResult(quad=upright, text_marks=30, char_height=20.0, candidates=2, seed=seed)
    expected = quality.measure(photo, seed).side_ratio
    assert quality.measure(photo, found).side_ratio == pytest.approx(expected)
    assert expected < 0.95                                              # 確認兩個四邊形真的量得出差別


def test_scoring_view_keeps_low_contrast_text_next_to_a_bright_window():
    """
    計分用的影像（平場校正後轉正）：暗螢幕上對比很低的字，旁邊有一大片很亮的窗戶（開發組 PHONE-008）。
    亮度拉伸如果用「整個範圍」的百分位，窗戶會把字壓縮到只剩幾個灰階、一個字都數不到；
    拉伸要在每個候選框轉正後各自做，數到的字要跟「每個框各自做平場校正」一樣多。
    """
    photo, truth = panel_photo(SKEWED)
    inside = cv2.fillPoly(np.zeros(photo.shape[:2], np.uint8), [np.int32(truth)], 255) > 0
    panel_color = np.float32([58, 48, 32])
    dim = photo.astype(np.float32)
    dim[inside] = panel_color + 0.2 * (dim[inside] - panel_color)          # 字的對比降到 20%
    dim = dim.astype(np.uint8)
    dim[:, 1000:] = 255                                                     # 面板右邊一大片窗戶

    view = screen.scoring_views(dim, [truth])[0]
    gray = cv2.cvtColor(screen._resize_long_side(dim, screen.SCORE_LONG_SIDE)[0], cv2.COLOR_BGR2GRAY)
    scale = screen.SCORE_LONG_SIDE / max(dim.shape[:2])
    each = screen.count_text_marks(screen.flat_field(screen.warp_quad(gray, truth * min(scale, 1.0),
                                                                     screen.SCORE_WARP_WIDTH))).count
    assert each >= screen.MIN_TEXT_MARKS
    assert screen.count_text_marks(view).count >= 0.9 * each


def test_line_candidates_are_capped_and_ranked_by_support():
    """直線組合可能有上千個；只留邊的支撐度最高的 MAX_CANDIDATES 個去計分（處理時間才不會暴增）。"""
    photo, truth = panel_photo(SKEWED)
    found = screen_lines.find_line_quads(photo, truth)
    assert 0 < len(found) <= screen_lines.MAX_CANDIDATES
    supports = [candidate.support for candidate in found]
    assert supports == sorted(supports, reverse=True)
