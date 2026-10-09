"""
把標註畫在圖上（overlay.py）：PNG 讀寫、框畫在對的位置、不改原圖。

    pytest app/modules/evidence_ocr/tests/test_overlay.py -q
"""

from pathlib import Path

from data_factory.generators.generate_m2 import Canvas

from app.modules.evidence_ocr import overlay
from app.modules.evidence_ocr.labeling import M2_DIR


def make_png(tmp_path: Path, width: int = 100, height: int = 60) -> bytes:
    path = tmp_path / "x.png"
    Canvas(width, height, color=(0, 0, 0)).write_png(path)
    return path.read_bytes()


def pixel(png: bytes, x: int, y: int) -> tuple[int, int, int]:
    width, _, pixels = overlay.decode_png(png)
    return tuple(pixels[(y * width + x) * 3:(y * width + x) * 3 + 3])


def test_round_trip_keeps_pixels(tmp_path):
    png = make_png(tmp_path)
    width, height, pixels = overlay.decode_png(png)
    assert (width, height) == (100, 60)
    assert overlay.decode_png(overlay.encode_png(width, height, pixels)) == (width, height, pixels)


def test_real_generated_image_decodes():
    width, height, _ = overlay.decode_png((M2_DIR / "images/clean/m2_clean_001.png").read_bytes())
    assert (width, height) == (640, 360)


def test_boxes_are_drawn_just_outside_the_text(tmp_path):
    png = make_png(tmp_path)
    truth = {"screen_region": [[0, 0], [99, 0], [99, 59], [0, 59]],
             "text_regions": [{"text": "SAT 12.0 C", "bbox": [20, 20, 40, 30]}],
             "readings": [{"name": "SAT", "value": 12.0, "unit": "C", "bbox": [20, 20, 40, 30]}]}
    drawn = overlay.draw_labels(png, truth)
    assert pixel(drawn, 50, 0) == overlay.SCREEN_COLOR
    assert pixel(drawn, 18, 25) == overlay.TEXT_COLOR, "文字框在 bbox 外 2 px"
    assert pixel(drawn, 15, 25) == overlay.READING_COLOR, "讀值框在 bbox 外 5 px，跟文字框分得開"
    assert pixel(drawn, 30, 25) == (0, 0, 0), "框裡面的字不會被蓋到"
    assert pixel(png, 50, 0) == (0, 0, 0), "原圖不變"


def test_no_annotation_draws_nothing(tmp_path):
    png = make_png(tmp_path)
    assert overlay.decode_png(overlay.draw_labels(png, {})) == overlay.decode_png(png)
