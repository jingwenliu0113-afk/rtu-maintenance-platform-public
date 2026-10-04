"""
上傳圖片的檢查（image_files.py）：格式判斷、解碼、尺寸。

    pytest app/modules/evidence_ocr/tests/test_image_files.py -q
"""

import io

import cv2
import numpy as np
import pytest
from PIL import Image

from app.modules.evidence_ocr.image_files import (MIN_SHORT_SIDE_PIXELS, ImageCheckError, check_image,
                                                  decode_image, detect_image_format)
from app.modules.evidence_ocr.tests.m2_images import png_bytes


def encoded(extension: str, width: int = 640, height: int = 360) -> bytes:
    """用 OpenCV 做一張指定格式的圖。"""
    ok, data = cv2.imencode(extension, np.full((height, width, 3), 200, dtype=np.uint8))
    assert ok
    return data.tobytes()


@pytest.mark.parametrize("extension, expected", [(".jpg", "jpeg"), (".png", "png"), (".webp", "webp")])
def test_detects_the_three_required_formats(extension, expected):
    assert detect_image_format(encoded(extension)) == expected


@pytest.mark.parametrize("data", [b"", b"hello", b"GIF89a....", b"RIFF....WAVE"])
def test_other_files_are_not_images(data):
    assert detect_image_format(data) is None


@pytest.mark.parametrize("extension, content_type, suffix", [
    (".jpg", "image/jpeg", ".jpg"), (".png", "image/png", ".png"), (".webp", "image/webp", ".webp")])
def test_check_image_returns_real_format_and_size(extension, content_type, suffix):
    image = check_image(encoded(extension, 800, 450))
    assert (image.content_type, image.extension) == (content_type, suffix)
    assert (image.width, image.height) == (800, 450)
    assert image.pixels.shape == (450, 800, 3)


def test_broken_file_with_png_header_cannot_be_decoded():
    with pytest.raises(ImageCheckError) as error:
        check_image(png_bytes()[:40])          # 只有開頭，內容被截斷
    assert error.value.code == "IMAGE_DECODE_FAILED"


def test_text_file_is_unsupported():
    with pytest.raises(ImageCheckError) as error:
        check_image(b"not an image at all")
    assert error.value.code == "UNSUPPORTED_IMAGE_TYPE"


def test_too_small_image_is_rejected_with_details():
    with pytest.raises(ImageCheckError) as error:
        check_image(png_bytes(MIN_SHORT_SIDE_PIXELS + 100, MIN_SHORT_SIDE_PIXELS - 1))
    assert error.value.code == "IMAGE_TOO_SMALL"
    assert error.value.details["min_short_side"] == MIN_SHORT_SIDE_PIXELS


def test_exactly_minimum_size_is_accepted():
    image = check_image(png_bytes(MIN_SHORT_SIDE_PIXELS, MIN_SHORT_SIDE_PIXELS))
    assert image.width == MIN_SHORT_SIDE_PIXELS


def test_phone_photo_is_turned_upright_by_exif_orientation():
    """手機直拍的照片 EXIF 記著「要轉 90 度」：解碼後寬高要對調，跟瀏覽器看到的一樣。"""
    photo = Image.new("RGB", (300, 200), "white")
    exif = photo.getexif()
    exif[274] = 6                              # 274 是 Orientation 標籤；6 代表要順時針轉 90 度
    buffer = io.BytesIO()
    photo.save(buffer, "JPEG", exif=exif.tobytes())
    assert decode_image(buffer.getvalue()).shape[:2] == (300, 200)
