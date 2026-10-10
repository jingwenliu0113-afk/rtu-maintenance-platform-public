"""
平場校正的大範圍高斯模糊改用 FFT 計算（screen.gaussian_blur）：結果要跟 cv2.GaussianBlur 一樣，只是比較快。
（2026-10-10：開發組手機照找螢幕 65% 的時間花在這個模糊，詳見 screen.gaussian_blur 的說明。）
不讀資料集，也不需要 Tesseract。

    pytest app/modules/evidence_ocr/tests/test_flat_field_speed.py -q
"""

import cv2
import numpy as np
import pytest

from app.modules.evidence_ocr import screen

RNG = np.random.default_rng(0)


def random_image(height: int, width: int) -> np.ndarray:
    return (RNG.random((height, width)) * 255).astype(np.float32)


@pytest.mark.parametrize("height, width", [(754, 480), (1200, 480), (480, 640), (300, 480)])
def test_large_sigma_blur_matches_opencv(height, width):
    """σ 夠大（改用 FFT）時，跟 cv2.GaussianBlur 同核、同邊界補法，差距只有浮點誤差。"""
    image = random_image(height, width)
    sigma = max(screen.FFT_MIN_SIGMA, 0.08 * height)
    expected = cv2.GaussianBlur(image, (0, 0), sigma)
    assert np.abs(screen.gaussian_blur(image, sigma) - expected).max() < 1e-3


def test_kernel_wider_than_image_still_matches():
    """核比圖還寬（邊界要反射好幾次）也要一樣。"""
    image = random_image(120, 90)
    sigma = 40.0
    assert np.abs(screen.gaussian_blur(image, sigma) - cv2.GaussianBlur(image, (0, 0), sigma)).max() < 1e-3


def test_small_sigma_uses_opencv_directly():
    """σ 小於門檻時直接用 cv2.GaussianBlur（小核 FFT 反而慢），結果逐位元相同。"""
    image = random_image(200, 300)
    sigma = screen.FFT_MIN_SIGMA - 1
    assert np.array_equal(screen.gaussian_blur(image, sigma), cv2.GaussianBlur(image, (0, 0), sigma))


def reference_flat_field(gray: np.ndarray, sigma: float) -> np.ndarray:
    """原本的平場校正：直接用 cv2.GaussianBlur。"""
    image = gray.astype(np.float32)
    return screen._stretch(image - cv2.GaussianBlur(image, (0, 0), sigma))


def test_default_flat_field_is_bit_identical():
    """
    預設（讀字前的平場校正用）必須跟原本逐位元相同：送給 Tesseract 的圖只要少數像素差 1，讀出來的字就可能不同
    （2026-10-10 開發組 PHONE-008 的 OAD 因此沒讀到）。
    """
    gray = (RNG.random((754, 480)) * 255).astype(np.uint8)
    assert np.array_equal(screen.flat_field(gray), reference_flat_field(gray, 0.08 * gray.shape[0]))
    assert np.array_equal(screen.flat_field(gray, 120.0), reference_flat_field(gray, 120.0))


def test_fast_flat_field_differs_at_most_one_level():
    """找螢幕計分用的 fast 版本：每個像素最多差 1 個灰階。"""
    gray = (RNG.random((754, 480)) * 255).astype(np.uint8)
    difference = np.abs(screen.flat_field(gray, fast=True).astype(int)
                        - reference_flat_field(gray, 0.08 * gray.shape[0]).astype(int))
    assert difference.max() <= 1


def test_only_screen_scoring_uses_fast(monkeypatch):
    """scoring_views（找螢幕）打開 fast；其他地方（例如 preprocess）不傳就是預設的 cv2 版本。"""
    calls = []
    original = screen.flat_field
    monkeypatch.setattr(screen, "flat_field", lambda gray, sigma=None, fast=False: calls.append(fast) or original(gray, sigma, fast))
    image = (RNG.random((400, 600, 3)) * 255).astype(np.uint8)
    screen.scoring_views(image, [np.array([[50, 50], [550, 50], [550, 350], [50, 350]], np.float32)])
    assert calls == [True]
