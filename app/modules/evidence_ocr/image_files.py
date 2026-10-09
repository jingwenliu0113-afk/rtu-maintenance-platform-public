"""
M2 上傳圖片的檢查：格式、能不能解碼、尺寸（docs/02 第 4.1 節）。

在整體流程中的位置：

    使用者上傳 → 【這個檔案：檢查是不是合格的圖片】 → evidence_store.py 存檔 → baseline.py 辨識

為什麼不能只看瀏覽器送來的 content_type：
    content_type 是上傳的人自己宣稱的，副檔名改成 .png 的文字檔也能宣稱是 image/png。
    所以這裡看檔案開頭的「魔術數字」（每種格式固定的開頭位元組），再真的解碼一次，
    解碼失敗就回「圖片無法解碼」，不會把壞檔存起來、也不會丟給 OCR。

用到的套件：OpenCV（cv2.imdecode 讀 JPEG／PNG／WebP，會照 EXIF 的拍攝方向自動轉正）。
"""

from dataclasses import dataclass

import cv2
import numpy as np

# docs/02 第 4.1 節：必做格式 JPEG、PNG、WebP
#   key：格式名稱；value：(檔案開頭的位元組, 從第幾個位元組開始比對)
#   WebP 比較特別：開頭是 "RIFF"，第 8～11 個位元組才是 "WEBP"
FORMAT_SIGNATURES: dict[str, list[tuple[bytes, int]]] = {
    "jpeg": [(b"\xff\xd8\xff", 0)],
    "png": [(b"\x89PNG\r\n\x1a\n", 0)],
    "webp": [(b"RIFF", 0), (b"WEBP", 8)],
}
# 每種格式對應的 content_type 和存檔時用的副檔名
FORMAT_CONTENT_TYPES = {"jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
FORMAT_EXTENSIONS = {"jpeg": ".jpg", "png": ".png", "webp": ".webp"}

# docs/02 第 4.1 節：「像素過小」要回可理解的錯誤。
# 短邊少於 200 px 時，面板上的字通常只剩幾個像素高，任何 OCR 都讀不出來，直接請使用者重拍。
# （資料集裡最小的是合成圖 640×360，手機照片都是 3000 px 以上，不會被誤擋。）
MIN_SHORT_SIDE_PIXELS = 200


@dataclass
class CheckedImage:
    """檢查通過的圖片：格式、寬高，以及解碼後的像素（OpenCV 的 BGR 陣列，給 OCR 用）。"""
    image_format: str          # "jpeg"、"png" 或 "webp"
    content_type: str          # 依實際格式決定，不是上傳者宣稱的
    extension: str             # 存檔用的副檔名，例如 ".jpg"
    width: int
    height: int
    pixels: np.ndarray         # 形狀是 (高, 寬, 3)，顏色順序 BGR


class ImageCheckError(Exception):
    """圖片不合格。code 對應 API 的錯誤代碼，message 是給使用者看的中文說明。"""

    def __init__(self, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def detect_image_format(data: bytes) -> str | None:
    """
    看檔案開頭的位元組，判斷是 JPEG、PNG 還是 WebP。
    回傳格式名稱（"jpeg"／"png"／"webp"）；都不是就回 None。
    """
    for image_format, signatures in FORMAT_SIGNATURES.items():
        if all(data[offset:offset + len(signature)] == signature for signature, offset in signatures):
            return image_format
    return None


def decode_image(data: bytes) -> np.ndarray | None:
    """
    把圖片的位元組解碼成像素陣列；解碼失敗回 None。

    用 cv2.imdecode 從記憶體解碼，而不是 cv2.imread 讀檔案路徑：
    Windows 上 OpenCV 讀中文檔名的路徑會失敗，從位元組解碼就沒有這個問題。
    IMREAD_COLOR 會照 EXIF 記錄的拍攝方向轉正（手機直拍的照片不會躺著）。
    """
    if not data:
        return None
    pixels = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    return pixels if pixels is not None and pixels.size > 0 else None


def check_image(data: bytes) -> CheckedImage:
    """
    上傳圖片的完整檢查，依序：
      1. 檔案開頭是不是 JPEG／PNG／WebP（不是 → UNSUPPORTED_IMAGE_TYPE）
      2. 能不能真的解碼（壞檔、只有開頭像圖片 → IMAGE_DECODE_FAILED）
      3. 短邊夠不夠大（太小 → IMAGE_TOO_SMALL）
    全部通過回傳 CheckedImage；任何一項不通過就丟 ImageCheckError。
    （檔案大小上限 10 MB 在 router 讀檔時就檢查了，這裡不重複。）
    """
    image_format = detect_image_format(data)
    if image_format is None:
        raise ImageCheckError("UNSUPPORTED_IMAGE_TYPE", "只接受 JPEG、PNG 或 WebP 圖片")

    pixels = decode_image(data)
    if pixels is None:
        raise ImageCheckError("IMAGE_DECODE_FAILED", "圖片無法解碼，請改用 JPEG、PNG 或 WebP。")

    height, width = pixels.shape[:2]
    if min(width, height) < MIN_SHORT_SIDE_PIXELS:
        raise ImageCheckError(
            "IMAGE_TOO_SMALL",
            f"圖片太小（{width}×{height}），短邊至少要 {MIN_SHORT_SIDE_PIXELS} px，請靠近一點重拍。",
            {"width": width, "height": height, "min_short_side": MIN_SHORT_SIDE_PIXELS},
        )

    return CheckedImage(
        image_format=image_format,
        content_type=FORMAT_CONTENT_TYPES[image_format],
        extension=FORMAT_EXTENSIONS[image_format],
        width=width,
        height=height,
        pixels=pixels,
    )
