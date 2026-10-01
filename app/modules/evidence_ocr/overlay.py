"""
把標註畫在圖上，給人核對框的位置對不對（docs/02 第 6.3 節）：綠＝螢幕範圍、黃＝每段文字、紅＝讀值。

只用 Python 內建的 zlib，不另外裝套件。只讀得懂 8-bit RGB／RGBA 的 PNG（generate_m2.py 產生的圖都是），
畫完另外產生一份新的 PNG，原圖和 labels.jsonl 都不會改。
"""

import binascii
import struct
import zlib
from typing import Any

SCREEN_COLOR = (0, 230, 118)    # 綠
TEXT_COLOR = (255, 214, 0)      # 黃
READING_COLOR = (255, 59, 107)  # 紅
LEGEND = "綠＝螢幕範圍、黃＝文字、紅＝讀值"


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else (b if pb <= pc else c)


def decode_png(data: bytes) -> tuple[int, int, bytearray]:
    """PNG → (寬, 高, RGB 像素)。"""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("不是 PNG")
    offset, idat = 8, bytearray()
    width = height = channels = 0
    while offset < len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        kind = data[offset + 4:offset + 8]
        body = data[offset + 8:offset + 8 + length]
        if kind == b"IHDR":
            width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", body)
            if depth != 8 or color not in (2, 6) or interlace:
                raise ValueError("只支援 8-bit RGB／RGBA、非交錯的 PNG")
            channels = 3 if color == 2 else 4
        elif kind == b"IDAT":
            idat.extend(body)
        elif kind == b"IEND":
            break
        offset += 12 + length
    raw = zlib.decompress(bytes(idat))
    stride = width * channels
    pixels = bytearray(width * height * 3)
    previous = bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        kind, line = raw[start], bytearray(raw[start + 1:start + 1 + stride])
        for i in range(stride):
            left = line[i - channels] if i >= channels else 0
            up = previous[i]
            up_left = previous[i - channels] if i >= channels else 0
            if kind == 1:
                line[i] = (line[i] + left) & 0xFF
            elif kind == 2:
                line[i] = (line[i] + up) & 0xFF
            elif kind == 3:
                line[i] = (line[i] + (left + up) // 2) & 0xFF
            elif kind == 4:
                line[i] = (line[i] + _paeth(left, up, up_left)) & 0xFF
        for x in range(width):
            pixels[(y * width + x) * 3:(y * width + x) * 3 + 3] = line[x * channels:x * channels + 3]
        previous = line
    return width, height, pixels


def encode_png(width: int, height: int, pixels: bytearray) -> bytes:
    """RGB 像素 → PNG（跟 generate_m2.py 的 Canvas.write_png 一樣的寫法）。"""
    stride = width * 3
    scanlines = bytearray()
    for y in range(height):
        scanlines.append(0)
        scanlines.extend(pixels[y * stride:(y + 1) * stride])

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", binascii.crc32(kind + body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(scanlines), 9)) + chunk(b"IEND", b""))


def _dot(pixels: bytearray, width: int, height: int, x: int, y: int, color: tuple[int, int, int], size: int) -> None:
    for dy in range(size):
        for dx in range(size):
            px, py = x + dx, y + dy
            if 0 <= px < width and 0 <= py < height:
                pixels[(py * width + px) * 3:(py * width + px) * 3 + 3] = bytes(color)


def _line(pixels, width, height, start, end, color, size) -> None:
    """Bresenham 直線。"""
    (x0, y0), (x1, y1) = (round(v) for v in start), (round(v) for v in end)
    dx, dy = abs(x1 - x0), -abs(y1 - y0)
    sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
    error = dx + dy
    while True:
        _dot(pixels, width, height, x0, y0, color, size)
        if x0 == x1 and y0 == y1:
            return
        twice = 2 * error
        if twice >= dy:
            error += dy
            x0 += sx
        if twice <= dx:
            error += dx
            y0 += sy


def _polygon(pixels, width, height, points, color, size) -> None:
    for i, point in enumerate(points):
        _line(pixels, width, height, point, points[(i + 1) % len(points)], color, size)


def _box(pixels, width, height, bbox, color, size, margin) -> None:
    """框畫在 bbox 外面一點（margin px），才不會蓋到字。"""
    x0, y0, x1, y1 = bbox[0] - margin, bbox[1] - margin, bbox[2] + margin, bbox[3] + margin
    _polygon(pixels, width, height, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], color, size)


def draw_labels(png: bytes, truth: dict[str, Any]) -> bytes:
    """在圖上畫出 ground_truth 的 screen_region、text_regions、readings 的 bbox，回傳新的 PNG。"""
    width, height, pixels = decode_png(png)
    if truth.get("screen_region"):
        _polygon(pixels, width, height, truth["screen_region"], SCREEN_COLOR, 3)
    for region in truth.get("text_regions") or []:
        _box(pixels, width, height, region["bbox"], TEXT_COLOR, 2, 2)
    for reading in truth.get("readings") or []:
        if reading.get("bbox"):
            _box(pixels, width, height, reading["bbox"], READING_COLOR, 2, 5)
    return encode_png(width, height, pixels)
