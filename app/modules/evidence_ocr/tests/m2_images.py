"""
M2 測試用的圖片：在記憶體裡現做，不讀資料集（尤其不碰 holdout）。

    png_bytes(寬, 高)        一張白底 PNG
    png_of_size(位元組數)    一張剛好那麼大的「合格」PNG（測 10 MB 上限用）
    text_image(文字)         白底黑字的圖，給真的 Tesseract 讀（測 OCR 引擎有接上）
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
