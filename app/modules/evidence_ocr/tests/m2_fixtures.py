"""
M2 標註工具測試用的小資料：格式照 labels.jsonl，但只有幾筆、檔案放在 tmp_path，不碰真的資料夾。
"""

import struct
from pathlib import Path
from typing import Any

from data_factory.common import write_jsonl
from data_factory.generators.generate_m2 import Canvas

# A 版面的 frame 是 (22, 20, 596, 320)：拍攝目標上面板的 4 個角
FRAME_A = [[22, 20], [618, 20], [618, 340], [22, 340]]
# 照片 1280×720，面板剛好放大兩倍：換算後每個 bbox 也是兩倍
PHOTO_SIZE = (1280, 720)
PHOTO_CORNERS = [[44, 40], [1236, 40], [1236, 680], [44, 680]]


def jpeg(tags: tuple[int, ...] = (), filler: bytes = b"") -> bytes:
    """最小的 JPEG 外殼：APP1 EXIF 的 IFD0 只放指定的標籤（0x8825 是 GPS）。不是真的能顯示的圖，測試用。"""
    entries = b"".join(struct.pack("<HHII", tag, 4, 1, 0) for tag in tags)
    tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", len(tags)) + entries + struct.pack("<I", 0)
    app1 = b"Exif\x00\x00" + tiff
    return b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xda\x00\x02" + filler + b"\xff\xd9"


def _review() -> dict[str, Any]:
    return {"status": "pending", "reviewer": None, "notes": None}


def clean_row() -> dict[str, Any]:
    return {
        "image_id": "M2-CLEAN-001", "source_scene_id": "M2-SCENE-CLEAN-001", "kind": "clean_generated",
        "split": "development", "screen_template_id": "A0", "synthetic": True, "augmentation": None,
        "file_path": "images/clean/m2_clean_001.png", "file_status": "ready",
        "quality_status": "readable", "quality_issues": [],
        "ground_truth": {
            "asset_id": "RTU-01", "alarm_code": "E07", "status": "FAULT",
            "normalized_text": "RTU CONTROL UNIT RTU-01 ALARM E07 SAT 12.0 C OAD 35 % RAT 22.0 C STATUS FAULT",
            "readings": [{"name": "SAT", "value": 12.0, "unit": "C", "bbox": [55, 190, 232, 211]},
                         {"name": "RAT", "value": 22.0, "unit": "C", "bbox": [55, 230, 232, 251]},
                         {"name": "OAD", "value": 35, "unit": "%", "bbox": [335, 190, 476, 211]}],
            "screen_region": FRAME_A,
            "text_regions": [{"text": "RTU CONTROL", "bbox": [52, 48, 247, 69]}],
        },
        "manual_review": _review(),
    }


def phone_row(number: int = 1, split: str = "development") -> dict[str, Any]:
    return {
        "image_id": f"M2-PHONE-{number:03d}", "source_scene_id": f"M2-SCENE-PHONE-{number:03d}",
        "kind": "phone_recapture", "split": split, "screen_template_id": "A1", "synthetic": False,
        "augmentation": None, "file_path": f"images/phone/m2_phone_{number:03d}.png", "file_status": "pending_capture",
        "capture_target_path": f"capture_targets/m2_phone_target_{number:03d}.png", "capture_batch": "development",
        "quality_status": "pending_human_label", "quality_issues": [],
        "ground_truth": {
            "asset_id": "RTU-11", "alarm_code": None, "status": "NORMAL",
            "normalized_text": "RTU CONTROL ALARM NONE SAT 12.4 C OAD 35 %",
            "readings": [{"name": "SAT", "value": 12.4, "unit": "C"}, {"name": "OAD", "value": 35, "unit": "%"}],
            "screen_region": None,
            "reference_text_regions": [{"text": "RTU CONTROL", "bbox": [52, 48, 247, 69]},
                                       {"text": "ALARM NONE", "bbox": [55, 150, 232, 171]},
                                       {"text": "SAT 12.4 C", "bbox": [55, 190, 232, 211]},
                                       {"text": "OAD 35 %", "bbox": [335, 190, 476, 211]}],
            "bbox_pending_human_label": True,
        },
        "manual_review": _review(),
    }


def negative_row(number: int, kind: str, split: str = "development") -> dict[str, Any]:
    blank = kind == "blank"
    return {
        "image_id": f"M2-NEG-{number:03d}", "source_scene_id": f"M2-SCENE-NEG-{number:03d}", "kind": "negative",
        "negative_kind": kind, "split": split, "screen_template_id": "A0" if blank else None, "synthetic": True,
        "augmentation": None, "file_path": f"images/negative/m2_negative_{number:03d}.png", "file_status": "ready",
        "quality_status": "needs_recapture" if blank else "unrelated", "quality_issues": ["blank"] if blank else [],
        "ground_truth": {"alarm_code": None, "readings": [], "screen_region": FRAME_A if blank else None,
                         "text_regions": [], "normalized_text": ""},
        "manual_review": _review(),
    }


def make_release(module_dir: Path) -> Path:
    """
    小小的 m2 資料夾：1 張乾淨圖、2 張手機實拍（001 已經拍了、002 還沒拍）、
    負例 004（空白）＋019（跟 004 一樣）、005（非設備）＋010（跟 005 一樣）。回傳 labels.jsonl。
    """
    rows = [clean_row(), phone_row(1), phone_row(2, "validation"), negative_row(4, "blank"),
            negative_row(5, "unrelated"), negative_row(10, "unrelated"), negative_row(19, "blank", "validation")]
    files = {
        "capture_targets/m2_phone_target_001.png": b"target-001",
        "capture_targets/m2_phone_target_002.png": b"target-002",
        "images/phone/m2_phone_001.jpg": jpeg(),
        "images/negative/m2_negative_004.png": b"blank",
        "images/negative/m2_negative_019.png": b"blank",
        "images/negative/m2_negative_005.png": b"sign",
        "images/negative/m2_negative_010.png": b"sign",
    }
    for relative, content in files.items():
        path = module_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    Canvas(8, 4).write_png(module_dir / "images/clean/m2_clean_001.png")   # 真的 PNG：iPad 版要嵌進 Excel
    labels = module_dir / "labels.jsonl"
    write_jsonl(labels, rows)
    return labels
