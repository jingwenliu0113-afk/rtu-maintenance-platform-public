from __future__ import annotations

import argparse
import binascii
import random
import struct
import zlib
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


def _panel_values(index: int) -> dict[str, Any]:
    fault_index = index % 4
    alarms = [None, "A101", "A205", "A310"]
    return {
        "asset_id": f"RTU-{(index % 30) + 1:02d}",
        "alarm_code": alarms[fault_index],
        "supply_air_temp_f": round(54.0 + (index % 9) * 0.7, 1),
        "return_air_temp_f": round(72.0 + (index % 7) * 0.8, 1),
        "oa_damper_pct": [35, 5, 48, 22][fault_index],
        "status": "NORMAL" if fault_index == 0 else "FAULT",
    }


def _draw_panel(path: Path, values: dict[str, Any], theme: int = 0) -> list[dict[str, Any]]:
    backgrounds = [(12, 20, 26), (2, 32, 28), (25, 25, 42)]
    accents = [(67, 217, 173), (255, 196, 61), (91, 177, 255)]
    canvas = Canvas(color=backgrounds[theme % len(backgrounds)])
    canvas.rectangle(22, 20, 596, 320, (30, 44, 52))
    canvas.rectangle(36, 34, 568, 48, (8, 13, 17))
    regions: list[dict[str, Any]] = []

    def add(label: str, value: str, x: int, y: int, color=(220, 244, 236)) -> None:
        text = f"{label}: {value}"
        bbox = canvas.text(x, y, text, scale=3, color=color)
        regions.append({"text": text, "bbox": bbox})

    canvas.text(52, 48, "RTU CONTROL", scale=3, color=accents[theme % len(accents)])
    add("UNIT", values["asset_id"], 55, 110)
    add("ALARM", values["alarm_code"] or "NONE", 55, 150, (255, 112, 104) if values["alarm_code"] else (130, 230, 160))
    add("SUPPLY", f"{values['supply_air_temp_f']:.1f} F", 55, 190)
    add("RETURN", f"{values['return_air_temp_f']:.1f} F", 55, 230)
    add("OA DAMPER", f"{values['oa_damper_pct']} %", 335, 190)
    add("STATUS", values["status"], 335, 230, (255, 112, 104) if values["status"] == "FAULT" else (130, 230, 160))
    canvas.write_png(path)
    return regions


def _draw_negative(path: Path, index: int) -> tuple[str, list[str]]:
    canvas = Canvas()
    kind = index % 3
    if kind == 0:
        canvas.rectangle(0, 0, WIDTH, HEIGHT, (251, 251, 247))
        status, issues = "needs_recapture", ["overexposed", "no_readable_screen"]
    elif kind == 1:
        rng = random.Random(9000 + index)
        for _ in range(1200):
            x, y = rng.randrange(WIDTH), rng.randrange(HEIGHT)
            shade = rng.randrange(10, 65)
            canvas.rectangle(x, y, rng.randrange(2, 15), rng.randrange(2, 10), (shade, shade, shade))
        status, issues = "needs_recapture", ["severe_blur", "no_readable_screen"]
    else:
        canvas.rectangle(30, 30, 580, 300, (245, 239, 220))
        canvas.text(130, 140, "MEETING ROOM", scale=6, color=(35, 35, 35))
        status, issues = "unrelated", ["not_equipment_screen"]
    canvas.write_png(path)
    return status, issues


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


def generate_m2_dataset(output_dir: Path, plan: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    plan = plan or load_dataset_plan()
    config = plan["modules"]["m2"]
    counts = config["core_images"]
    rows: list[dict[str, Any]] = []

    for index in range(counts["clean_generated"]):
        values = _panel_values(index)
        relative = Path("images") / "clean" / f"m2_clean_{index + 1:03d}.png"
        regions = _draw_panel(output_dir / relative, values, theme=index % 3)
        rows.append(
            {
                "image_id": f"M2-CLEAN-{index + 1:03d}",
                "source_scene_id": f"M2-SCENE-CLEAN-{index + 1:03d}",
                "kind": "clean_generated",
                "split": _split_for("clean_generated", index),
                "file_path": relative.as_posix(),
                "file_status": "ready",
                "quality_status": "readable",
                "quality_issues": [],
                "ground_truth": {**values, "text_regions": regions},
                "manual_review": {"status": "pending", "reviewer": None, "notes": None},
            }
        )

    capture_target_dir = output_dir / "capture_targets"
    for index in range(counts["phone_recapture"]):
        values = _panel_values(100 + index)
        target_relative = Path("capture_targets") / f"m2_phone_target_{index + 1:03d}.png"
        regions = _draw_panel(capture_target_dir / target_relative.name, values, theme=(index + 1) % 3)
        expected_relative = Path("images") / "phone" / f"m2_phone_{index + 1:03d}.png"
        rows.append(
            {
                "image_id": f"M2-PHONE-{index + 1:03d}",
                "source_scene_id": f"M2-SCENE-PHONE-{index + 1:03d}",
                "kind": "phone_recapture",
                "split": _split_for("phone_recapture", index),
                "file_path": expected_relative.as_posix(),
                "file_status": "pending_capture",
                "capture_target_path": target_relative.as_posix(),
                "capture_instruction": "Display this target full-screen and photograph it once; do not reuse a clean-dataset scene.",
                "quality_status": "pending_human_label",
                "quality_issues": [],
                "ground_truth": {**values, "reference_text_regions": regions},
                "manual_review": {"status": "pending", "reviewer": None, "notes": None},
            }
        )

    for index in range(counts["negative"]):
        relative = Path("images") / "negative" / f"m2_negative_{index + 1:03d}.png"
        status, issues = _draw_negative(output_dir / relative, index)
        rows.append(
            {
                "image_id": f"M2-NEG-{index + 1:03d}",
                "source_scene_id": f"M2-SCENE-NEG-{index + 1:03d}",
                "kind": "negative",
                "split": _split_for("negative", index),
                "file_path": relative.as_posix(),
                "file_status": "ready",
                "quality_status": status,
                "quality_issues": issues,
                "ground_truth": {"alarm_code": None, "text_regions": []},
                "manual_review": {"status": "pending", "reviewer": None, "notes": None},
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
