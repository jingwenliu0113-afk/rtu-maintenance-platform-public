"""
M2 測試用的圖片：在記憶體裡現做，不讀資料集（尤其不碰 holdout）。

    png_bytes(寬, 高)        一張白底 PNG
    png_of_size(位元組數)    一張剛好那麼大的「合格」PNG（測 10 MB 上限用）
    text_image(文字)         白底黑字的圖，給真的 Tesseract 讀（測 OCR 引擎有接上）
    panel_photo(四個角)      把假面板「拍」進房間照片（可以斜拍），回傳 (照片, 面板四個角)
    with_glare_band(照片)    加一條斜的反光亮帶（找螢幕的失敗情況）
    with_dark_stand(照片)    在面板下面加一個深色支架（找螢幕的失敗情況）
"""

import struct
import zlib

import cv2
import numpy as np


def png_bytes(width: int = 640, height: int = 360) -> bytes:
    """一張白底的 PNG（用 OpenCV 編碼）。"""
    ok, encoded = cv2.imencode(".png", np.full((height, width, 3), 255, dtype=np.uint8))
    assert ok
    return encoded.tobytes()


def png_of_size(total_bytes: int) -> bytes:
    """
    一張剛好 total_bytes 位元組、而且能正常解碼的 PNG。

    做法：PNG 是一個個「區塊（chunk）」組成的，名稱第一個字母小寫的區塊叫「附屬區塊」，
    看不懂的解碼器會直接跳過。所以在結尾的 IEND 前面塞一個裝滿 0 的附屬區塊（名稱 "pdNg"），
    把檔案撐到指定大小，圖片內容完全不受影響。
    """
    base = png_bytes()
    end_chunk = base[-12:]                         # IEND 區塊固定 12 個位元組
    padding_size = total_bytes - len(base) - 12    # 每個區塊另外有 12 個位元組的長度、名稱、檢查碼
    assert padding_size >= 0, "目標大小比一張最小的 PNG 還小"
    body = b"\0" * padding_size
    chunk = (struct.pack(">I", len(body)) + b"pdNg" + body
             + struct.pack(">I", zlib.crc32(b"pdNg" + body) & 0xFFFFFFFF))
    data = base[:-12] + chunk + end_chunk
    assert len(data) == total_bytes
    return data


def text_image(text: str, width: int = 1100, height: int = 160) -> np.ndarray:
    """白底黑字的圖（OpenCV BGR 陣列），字夠大、夠清楚，任何正常安裝的 Tesseract 都讀得出來。"""
    image = np.full((height, width, 3), 255, dtype=np.uint8)
    cv2.putText(image, text, (25, 105), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 0), 4, cv2.LINE_AA)
    return image


# 改良版測試用的「假面板照片」：深色面板上有幾行白字，放在淺色的房間背景裡（可以斜拍）
PANEL_LINES = ("RTU CONTROL", "UNIT RTU-01", "ALARM E07", "SAT 12.4 C", "RAT 22.0 C")
PANEL_SIZE = (640, 360)


def panel_image(lines: tuple[str, ...] = PANEL_LINES) -> np.ndarray:
    """640×360 的面板：深藍灰底、白色等寬字，一行一行排好（像 generate_m2 的畫面）。"""
    width, height = PANEL_SIZE
    panel = np.full((height, width, 3), (58, 48, 32), dtype=np.uint8)
    for index, line in enumerate(lines):
        cv2.putText(panel, line, (40, 60 + index * 55), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (235, 235, 235), 2,
                    cv2.LINE_AA)
    return panel


def panel_photo(corners: list[list[int]] | None = None, size: tuple[int, int] = (1280, 960),
                lines: tuple[str, ...] = PANEL_LINES) -> tuple[np.ndarray, np.ndarray]:
    """
    把面板「拍」進一張淺色房間的照片：面板四個角放在 corners（左上、右上、右下、左下）。
    回傳 (照片, 面板四個角)。不給 corners 就正面放在中間。
    """
    width, height = size
    corners = corners or [[320, 240], [960, 240], [960, 600], [320, 600]]
    background = np.full((height, width, 3), 200, dtype=np.uint8)
    background[:, :, 0] = np.linspace(170, 220, width, dtype=np.uint8)[None, :]     # 一點點漸層，不是死白
    panel = panel_image(lines)
    source = np.float32([[0, 0], [PANEL_SIZE[0], 0], [PANEL_SIZE[0], PANEL_SIZE[1]], [0, PANEL_SIZE[1]]])
    target = np.float32(corners)
    matrix = cv2.getPerspectiveTransform(source, target)
    warped = cv2.warpPerspective(panel, matrix, (width, height))
    mask = cv2.warpPerspective(np.full(panel.shape[:2], 255, np.uint8), matrix, (width, height))
    photo = background.copy()
    photo[mask > 0] = warped[mask > 0]
    return photo, target


def with_glare_band(photo: np.ndarray, offset: float = 380, slope: float = 0.8, width: float = 60) -> np.ndarray:
    """
    在照片上加一條斜斜的亮帶，模擬窗戶在螢幕上的反光（開發組 PHONE-008 的情況）。
    亮帶沿著「x − slope·y = offset」這條線，寬度大約 width 像素（高斯分佈）；最亮的地方蓋掉原本 75% 的亮度。
    螢幕的區塊會被亮帶切成兩塊，舊的找螢幕方法（找完整的一塊區域）會挑到一條斜切過螢幕的邊。
    """
    height, width_px = photo.shape[:2]
    ys, xs = np.mgrid[0:height, 0:width_px]
    band = np.exp(-((xs - slope * ys - offset) / width) ** 2)[..., None]
    return np.clip(photo * (1 - 0.75 * band) + 235 * 0.75 * band, 0, 255).astype(np.uint8)


def with_dark_stand(photo: np.ndarray, panel_corners: np.ndarray) -> np.ndarray:
    """
    在面板底下畫一個跟面板底色很接近的深色支架（梯形），緊貼著面板的下緣（開發組 PHONE-012 的情況）。
    面板和支架會連成同一塊深色區域，舊的找螢幕方法會把支架也包進四邊形。
    """
    result = photo.copy()
    bottom_left, bottom_right = panel_corners[3], panel_corners[2]
    center_x = (bottom_left[0] + bottom_right[0]) / 2
    top_y = (bottom_left[1] + bottom_right[1]) / 2
    stand = np.int32([[center_x - 160, top_y - 5], [center_x + 160, top_y - 5],
                      [center_x + 260, top_y + 200], [center_x - 260, top_y + 200]])
    cv2.fillPoly(result, [stand], (50, 42, 30))
    return result
