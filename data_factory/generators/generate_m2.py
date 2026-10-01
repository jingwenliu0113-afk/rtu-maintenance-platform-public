from __future__ import annotations

import argparse
import binascii
import random
import struct
import zlib
from collections import Counter
from pathlib import Path
from typing import Any

from data_factory.common import load_dataset_plan, write_jsonl


FONT: dict[str, tuple[str, ...]] = {
    " ": ("00000",) * 7,
    "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
    ".": ("00000", "00000", "00000", "00000", "00000", "01100", "01100"),
    ":": ("00000", "01100", "01100", "00000", "01100", "01100", "00000"),
    "%": ("11001", "11010", "00100", "01000", "10110", "00110", "00000"),
    "/": ("00001", "00010", "00100", "01000", "10000", "00000", "00000"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "10000", "11110", "00001", "00001", "11110"),
    "6": ("01110", "10000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01111", "10000", "10000", "10000", "10000", "10000", "01111"),
    "D": ("11110", "10001", "10001", "10001", "10001", "10001", "11110"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01111", "10000", "10000", "10111", "10001", "10001", "01111"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("01110", "00100", "00100", "00100", "00100", "00100", "01110"),
    "J": ("00111", "00010", "00010", "00010", "10010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "10101", "01010"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
}

WIDTH = 640
HEIGHT = 360


class Canvas:
    def __init__(self, width: int = WIDTH, height: int = HEIGHT, color=(12, 20, 26)) -> None:
        self.width = width
        self.height = height
        self.pixels = bytearray(color * (width * height))

    def rectangle(self, x: int, y: int, width: int, height: int, color: tuple[int, int, int]) -> None:
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(self.width, x + width), min(self.height, y + height)
        for py in range(y0, y1):
            row = (py * self.width + x0) * 3
            for _ in range(x0, x1):
                self.pixels[row : row + 3] = bytes(color)
                row += 3

    def text(self, x: int, y: int, value: str, *, scale: int = 3, color=(220, 244, 236)) -> list[int]:
        cursor = x
        for char in value.upper():
            glyph = FONT.get(char, FONT[" "])
            for gy, line in enumerate(glyph):
                for gx, bit in enumerate(line):
                    if bit == "1":
                        self.rectangle(cursor + gx * scale, y + gy * scale, scale, scale, color)
            cursor += 6 * scale
        return [x, y, max(x, cursor - scale), y + 7 * scale]

    def write_png(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        scanlines = bytearray()
        stride = self.width * 3
        for y in range(self.height):
            scanlines.append(0)
            start = y * stride
            scanlines.extend(self.pixels[start : start + stride])

        def chunk(kind: bytes, data: bytes) -> bytes:
            return (
                struct.pack(">I", len(data))
                + kind
                + data
                + struct.pack(">I", binascii.crc32(kind + data) & 0xFFFFFFFF)
            )

        content = bytearray(b"\x89PNG\r\n\x1a\n")
        content.extend(chunk(b"IHDR", struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)))
        content.extend(chunk(b"IDAT", zlib.compress(bytes(scanlines), level=9)))
        content.extend(chunk(b"IEND", b""))
        path.write_bytes(content)


# ---------------------------------------------------------------------------
# 畫面內容與版面
#
# 防資料洩漏（docs/02 第 6.2 節）：鎖定測試（holdout）用「沒看過的畫面配置」和「沒看過的警報內容」。
#   開發／驗證：A 版面、0–2 號配色、DEV_ALARMS
#   鎖定測試：  B 版面、3–4 號配色、HOLDOUT_ALARMS
# 警報碼格式照契約範例（E07）；這些是自製的示範代碼，不對應真實故障，也不能拿來判斷故障類別。
# 注意：E05、E07、E12 剛好也是 ReliaTel 手冊（RT-SVD03N-EN）裡真的錯誤碼，意思跟這裡無關；Golden Case 因此用 E23。
# ---------------------------------------------------------------------------

DEV_ALARMS = (None, "E07", "E12", "E23")
HOLDOUT_ALARMS = (None, "E05", "E18", "E31")

BACKGROUNDS = [(12, 20, 26), (2, 32, 28), (25, 25, 42), (38, 20, 16), (16, 28, 44)]
ACCENTS = [(67, 217, 173), (255, 196, 61), (91, 177, 255), (255, 140, 90), (180, 150, 255)]
DEV_THEMES = (0, 1, 2)
HOLDOUT_THEMES = (3, 4)

LAYOUTS: dict[str, dict[str, Any]] = {
    "A": {
        "frame": (22, 20, 596, 320),
        "title": ("RTU CONTROL", 52, 48),
        "lines": {"UNIT": (55, 110), "ALARM": (55, 150), "SAT": (55, 190), "RAT": (55, 230),
                  "OAD": (335, 190), "STATUS": (335, 230)},
    },
    "B": {
        "frame": (60, 12, 520, 336),
        "title": ("ROOFTOP UNIT", 150, 30),
        "lines": {"ALARM": (90, 80), "STATUS": (90, 120), "UNIT": (90, 160), "SAT": (90, 200),
                  "RAT": (90, 240), "OAD": (90, 280)},
    },
}

# 負例要涵蓋 docs/02 第 6.1 節的五種：嚴重模糊、過曝、截斷、空白、非設備畫面
NEGATIVE_KINDS = ("blur", "overexposed", "cropped", "blank", "unrelated")
# 非設備畫面：每張畫不同的牌子（底色、字、字色），同一張圖才不會重複算、分散到不同組（docs/02 第 6.2 節）
UNRELATED_SIGNS = (
    ((245, 239, 220), "MEETING ROOM", (35, 35, 35)),
    ((40, 120, 70), "EXIT", (240, 250, 240)),
    ((70, 70, 80), "PARKING B2", (250, 210, 60)),
    ((200, 210, 225), "WAREHOUSE 3", (30, 40, 70)),
    ((150, 40, 40), "NO SMOKING", (250, 250, 250)),
    ((235, 225, 200), "LOBBY 1F", (60, 40, 20)),
)

TEXT_COLOR = (220, 244, 236)
ALERT_COLOR = (255, 112, 104)
OK_COLOR = (130, 230, 160)


def _panel_values(index: int, alarms: tuple[str | None, ...]) -> dict[str, Any]:
    alarm = alarms[index % len(alarms)]
    return {
        "asset_id": f"RTU-{(index % 30) + 1:02d}",
        "alarm_code": alarm,
        "status": "FAULT" if alarm else "NORMAL",
        # 讀值照 docs/02 第 4.2 節的 readings 格式，溫度用攝氏（docs/03 第 4.1 節）
        "readings": [
            {"name": "SAT", "value": round(12.0 + (index % 9) * 0.4, 1), "unit": "C"},   # 送風溫度
            {"name": "RAT", "value": round(22.0 + (index % 7) * 0.5, 1), "unit": "C"},   # 回風溫度
            {"name": "OAD", "value": [35, 5, 48, 22][index % 4], "unit": "%"},            # 外氣風門開度
        ],
    }


def _reading_text(reading: dict[str, Any]) -> str:
    value = reading["value"]
    shown = f"{value:.1f}" if isinstance(value, float) else str(value)
    return f"{reading['name']} {shown} {reading['unit']}"


def _clip_box(box: list[int]) -> list[int] | None:
    x0, y0, x1, y1 = max(0, box[0]), max(0, box[1]), min(WIDTH, box[2]), min(HEIGHT, box[3])
    return [x0, y0, x1, y1] if x1 > x0 and y1 > y0 else None


def _polygon(box: list[int] | None) -> list[list[int]] | None:
    if box is None:
        return None
    x0, y0, x1, y1 = box
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _draw_panel(
    canvas: Canvas,
    values: dict[str, Any],
    layout_id: str,
    theme: int,
    *,
    offset_x: int = 0,
    washed_out: bool = False,
    screen_off: bool = False,
) -> dict[str, Any]:
    """畫一個設備畫面，回傳這張圖的標註：螢幕位置、每行文字與 bbox、讀值、標準化文字。"""
    layout = LAYOUTS[layout_id]
    fx, fy, fw, fh = layout["frame"]
    fx += offset_x
    canvas.rectangle(fx, fy, fw, fh, (236, 236, 232) if washed_out else (30, 44, 52))
    screen = _polygon(_clip_box([fx, fy, fx + fw, fy + fh]))
    if screen_off:
        canvas.rectangle(fx + 14, fy + 14, fw - 28, fh - 28, (4, 6, 8))
        return {"screen_region": screen, "text_regions": [], "readings": [], "normalized_text": ""}

    def paint(color: tuple[int, int, int]) -> tuple[int, int, int]:
        return (218, 218, 214) if washed_out else color   # 過曝：字和背景幾乎同色

    readings = {reading["name"]: reading for reading in values["readings"]}
    line_text = {
        "UNIT": (f"UNIT {values['asset_id']}", TEXT_COLOR),
        "ALARM": (f"ALARM {values['alarm_code'] or 'NONE'}", ALERT_COLOR if values["alarm_code"] else OK_COLOR),
        "STATUS": (f"STATUS {values['status']}", ALERT_COLOR if values["status"] == "FAULT" else OK_COLOR),
        **{name: (_reading_text(reading), TEXT_COLOR) for name, reading in readings.items()},
    }
    title, tx, ty = layout["title"]
    regions = [{"text": title, "bbox": canvas.text(tx + offset_x, ty, title, scale=3, color=paint(ACCENTS[theme]))}]
    reading_boxes = []
    for key, (x, y) in layout["lines"].items():
        text, color = line_text[key]
        bbox = canvas.text(x + offset_x, y, text, scale=3, color=paint(color))
        regions.append({"text": text, "bbox": bbox})
        if key in readings:
            reading_boxes.append({**readings[key], "bbox": bbox})
    ordered = sorted(regions, key=lambda region: (region["bbox"][1], region["bbox"][0]))   # 由上而下、由左而右
    return {
        "screen_region": screen,
        "text_regions": ordered,
        "readings": reading_boxes,
        "normalized_text": " ".join(region["text"] for region in ordered),
    }


def _draw_negative(
    path: Path, index: int, kind: str, layout_id: str, theme: int, alarms: tuple[str | None, ...], variant: int = 0
) -> tuple[str, list[str], list[list[int]] | None]:
    """
    畫一張負例，回傳 (quality_status, quality_issues, screen_region)。
    variant：同一種負例、同一個畫面配置第幾次出現（0 是第一次，照原本的畫法）。
    空白和非設備畫面本來每次都畫成一樣的圖，要靠它畫得不一樣；其他三種每張本來就不同。
    """
    values = _panel_values(200 + index, alarms)
    if kind == "blur":
        canvas = Canvas()
        rng = random.Random(9000 + index)
        for _ in range(1200):
            x, y = rng.randrange(WIDTH), rng.randrange(HEIGHT)
            shade = rng.randrange(10, 65)
            canvas.rectangle(x, y, rng.randrange(2, 15), rng.randrange(2, 10), (shade, shade, shade))
        result = ("needs_recapture", ["blur"], None)
    elif kind == "overexposed":
        canvas = Canvas(color=(248, 248, 244))
        annotation = _draw_panel(canvas, values, layout_id, theme, washed_out=True)
        result = ("needs_recapture", ["overexposed"], annotation["screen_region"])
    elif kind == "cropped":
        canvas = Canvas(color=BACKGROUNDS[theme])
        annotation = _draw_panel(canvas, values, layout_id, theme, offset_x=430)   # 畫面大半在圖外
        result = ("needs_recapture", ["cropped"], annotation["screen_region"])
    elif kind == "blank":
        # 同一個配置的空白螢幕再出現時，背景調亮一點，才不會是同一張圖
        canvas = Canvas(color=tuple(min(255, channel + 14 * variant) for channel in BACKGROUNDS[theme]))
        annotation = _draw_panel(canvas, values, layout_id, theme, screen_off=True)   # 螢幕沒顯示
        result = ("needs_recapture", ["blank"], annotation["screen_region"])
    else:
        background, sign, color = UNRELATED_SIGNS[variant % len(UNRELATED_SIGNS)]
        canvas = Canvas()
        canvas.rectangle(30, 30, 580, 300, background)
        # 第一張（MEETING ROOM）照原本的位置；其他的字置中
        canvas.text(130 if variant == 0 else 30 + (580 - 36 * len(sign)) // 2, 140, sign, scale=6, color=color)
        result = ("unrelated", [], None)
    canvas.write_png(path)
    return result


def _split_for(kind: str, ordinal: int) -> str:
    limits = {
        "clean_generated": (40, 10, 10),
        "phone_recapture": (15, 5, 10),
        "negative": (15, 5, 10),
    }
    dev, validation, _ = limits[kind]
    if ordinal < dev:
        return "development"
    if ordinal < dev + validation:
        return "validation"
    return "holdout"


def _template_for(split: str, ordinal: int) -> tuple[str, int, tuple[str | None, ...]]:
    """依 split 決定版面、配色、警報碼組；鎖定測試的組合一律不出現在開發／驗證。"""
    if split == "holdout":
        return "B", HOLDOUT_THEMES[ordinal % len(HOLDOUT_THEMES)], HOLDOUT_ALARMS
    return "A", DEV_THEMES[ordinal % len(DEV_THEMES)], DEV_ALARMS


def _pending_review() -> dict[str, Any]:
    return {"status": "pending", "reviewer": None, "notes": None}


def generate_m2_dataset(output_dir: Path, plan: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    plan = plan or load_dataset_plan()
    config = plan["modules"]["m2"]
    counts = config["core_images"]
    rows: list[dict[str, Any]] = []

    for index in range(counts["clean_generated"]):
        split = _split_for("clean_generated", index)
        layout_id, theme, alarms = _template_for(split, index)
        values = _panel_values(index, alarms)
        relative = Path("images") / "clean" / f"m2_clean_{index + 1:03d}.png"
        canvas = Canvas(color=BACKGROUNDS[theme])
        annotation = _draw_panel(canvas, values, layout_id, theme)
        canvas.write_png(output_dir / relative)
        rows.append(
            {
                "image_id": f"M2-CLEAN-{index + 1:03d}",
                "source_scene_id": f"M2-SCENE-CLEAN-{index + 1:03d}",
                "kind": "clean_generated",
                "split": split,
                "screen_template_id": f"{layout_id}{theme}",
                "origin": "自製合成畫面（data_factory/generators/generate_m2.py），無第三方版權",
                "synthetic": True,
                "augmentation": None,
                "file_path": relative.as_posix(),
                "file_status": "ready",
                "quality_status": "readable",
                "quality_issues": [],
                "ground_truth": {
                    "asset_id": values["asset_id"],
                    "alarm_code": values["alarm_code"],
                    "status": values["status"],
                    **annotation,
                },
                "manual_review": _pending_review(),
            }
        )

    for index in range(counts["phone_recapture"]):
        split = _split_for("phone_recapture", index)
        layout_id, theme, alarms = _template_for(split, index + 1)
        values = _panel_values(100 + index, alarms)
        target_relative = Path("capture_targets") / f"m2_phone_target_{index + 1:03d}.png"
        canvas = Canvas(color=BACKGROUNDS[theme])
        annotation = _draw_panel(canvas, values, layout_id, theme)
        canvas.write_png(output_dir / target_relative)
        holdout = split == "holdout"
        rows.append(
            {
                "image_id": f"M2-PHONE-{index + 1:03d}",
                "source_scene_id": f"M2-SCENE-PHONE-{index + 1:03d}",
                "kind": "phone_recapture",
                "split": split,
                "screen_template_id": f"{layout_id}{theme}",
                "origin": "手機實拍自製畫面（拍攝目標由 generate_m2.py 產生）",
                "synthetic": False,
                "augmentation": None,
                "file_path": (Path("images") / "phone" / f"m2_phone_{index + 1:03d}.png").as_posix(),
                "file_status": "pending_capture",
                "capture_target_path": target_relative.as_posix(),
                "capture_batch": "holdout" if holdout else "development",
                "capture_instruction": (
                    "鎖定測試用：要和開發／驗證的目標分開、另找一個時段拍（換地點、光線或手機）。"
                    "把這張目標全螢幕顯示後拍一次。"
                    if holdout
                    else "把這張目標全螢幕顯示後拍一次；不要重複使用乾淨資料的畫面。"
                ),
                "quality_status": "pending_human_label",
                "quality_issues": [],
                "ground_truth": {
                    "asset_id": values["asset_id"],
                    "alarm_code": values["alarm_code"],
                    "status": values["status"],
                    # 數值已知；照片裡的位置不同，螢幕範圍與 bbox 要拍完後人工標
                    "readings": values["readings"],
                    "normalized_text": annotation["normalized_text"],
                    "screen_region": None,
                    "reference_text_regions": annotation["text_regions"],
                    "bbox_pending_human_label": True,
                },
                "manual_review": _pending_review(),
            }
        )

    seen_negatives: Counter = Counter()
    for index in range(counts["negative"]):
        split = _split_for("negative", index)
        layout_id, theme, alarms = _template_for(split, index)
        kind = NEGATIVE_KINDS[index % len(NEGATIVE_KINDS)]
        # 非設備畫面不看畫面配置，其他的看「同一種、同一個配置」出現過幾次
        variant_key = (kind,) if kind == "unrelated" else (kind, layout_id, theme)
        variant = seen_negatives[variant_key]
        seen_negatives[variant_key] += 1
        relative = Path("images") / "negative" / f"m2_negative_{index + 1:03d}.png"
        status, issues, screen_region = _draw_negative(
            output_dir / relative, index, kind, layout_id, theme, alarms, variant)
        rows.append(
            {
                "image_id": f"M2-NEG-{index + 1:03d}",
                "source_scene_id": f"M2-SCENE-NEG-{index + 1:03d}",
                "kind": "negative",
                "negative_kind": kind,
                "split": split,
                "screen_template_id": f"{layout_id}{theme}" if kind in ("overexposed", "cropped", "blank") else None,
                "origin": "自製合成負例（data_factory/generators/generate_m2.py）",
                "synthetic": True,
                "augmentation": None,
                "file_path": relative.as_posix(),
                "file_status": "ready",
                "quality_status": status,
                "quality_issues": issues,
                # 不可讀或無關的圖：系統應拒絕，不輸出警報碼與讀值（docs/02 第 5.3 節）
                "ground_truth": {
                    "alarm_code": None,
                    "readings": [],
                    "screen_region": screen_region,
                    "text_regions": [],
                    "normalized_text": "",
                },
                "manual_review": _pending_review(),
            }
        )

    if len(rows) != config["target_core_images"]:
        raise AssertionError("M2 generator did not produce the configured core image count")
    write_jsonl(output_dir / "labels.jsonl", rows)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate M2 panel images, negatives, and capture queue")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rows = generate_m2_dataset(args.output)
    pending = sum(row["file_status"] == "pending_capture" for row in rows)
    print(f"M2 wrote {len(rows)} core records; {pending} phone captures remain")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
