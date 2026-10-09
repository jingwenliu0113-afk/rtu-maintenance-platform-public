"""
M2 改良版第三段：把找到的螢幕轉正、放大、增強對比、去雜訊，做成適合 Tesseract 讀的圖（docs/02 第 3 節第 3 點、第 7.2 節第 1 點）。

在整體流程中的位置：

    screen.py 找到螢幕四個角 → quality.py 品質合格 → 【這個檔案：轉正與增強】 → ocr_engine.run_tesseract → parsing.py

每一步做什麼、為什麼（參數都是看開發組 development 比較出來的，見 2026-10-09～10 的工作紀錄）：

    1. 透視校正（rectify）
       用 screen.py 找到的四個角算出透視轉換矩陣（homography），把斜拍的螢幕拉回長方形。
       四個角先往外擴 1%（MARGIN_RATIO），避免找到的框剛好切到最外圈的字。
       不能擴太多：擴出去會包到黑色的螢幕外殼，Tesseract 自己的黑白門檻又會被外殼拉走（跟 10/9 找到的原因同一個機制，
       開發組 PHONE-010 擴 3% 時一個字都讀不到）。開發組比較 0%、1%、3%：
       警報碼對 14／15／11 張、CER 13.6%／12.0%／14.2%、可讀照片被誤擋 1／0／1 張，以警報碼和 CER 為主選 1%。
       代價：讀值對 64／57／67 筆、讀錯 51／49／43 筆，1% 在讀值上不是最好（照實記錄，不再為讀值另外調）。
       同時把字放大或縮小到大約 40 像素高（TARGET_CHAR_HEIGHT）：Tesseract 的 LSTM 模型在字高 30～40 像素時最準。
       開發組（可讀的手機照片 15 張＋合成畫面 10 張）比較 32、40、48 像素：
       40 像素時警報碼對 6/11、讀值對 26 筆；32 像素時警報碼只對 3/11；48 像素時讀值只對 14 筆。
       放大用 INTER_CUBIC（雙三次內插，比雙線性平滑），縮小用 INTER_AREA（面積平均，不會產生鋸齒）。

    2. 選灰階通道（_pick_gray_channel）
       彩色字（紅色警報、綠色狀態）用一般灰階（亮度）轉換時，紅字和深藍底的亮度很接近，對比會變差；
       改用「三個顏色裡最亮的那個」（HSV 的 V 通道）時紅字很亮，但手機拍到的藍底也會變亮。
       所以兩種都算，挑「Otsu 分得最開」（類間變異數占總變異數的比例 η 最大）的那一種，每張圖自己決定。
       η 只看中間 80% 的範圍（CHANNEL_CHECK_INNER）：四周可能包含螢幕外殼（很黑），算進去會變成「外殼 vs 螢幕」
       分得最開，而不是「字 vs 底色」（開發組 PHONE-010 就因此選錯通道，白字落在淺灰底上，一個字都讀不出來）。
       開發組：每張自己挑 → 警報碼 6/11、讀值對 26；固定用一般灰階 → 警報碼 5/11、讀值對 23。

    3. 去雜訊（_denoise_if_noisy）
       先估計這張圖的雜訊有多大（Immerkær 1996 的快速雜訊估計：用一個對平滑區域與直線邊緣都接近 0 的 3×3 核
       做摺積，剩下的就是雜訊），超過 NOISE_SIGMA_LIMIT 才用非局部平均（Non-Local Means）去雜訊。
       為什麼不是每張都做：開發組的合成畫面和手機照片雜訊都很小，每張都做 NLM 反而讓讀值少對 2 筆（字的邊緣被抹平），
       還多花約 0.15 秒；所以只在真的有雜訊（例如暗處高 ISO 拍的照片）時才做。

    4. 增強對比（_stretch_contrast）
       線性拉伸：把第 1 百分位的亮度拉到 0、第 99 百分位拉到 255，中間等比例放大。
       沒用 CLAHE（自適應直方圖等化）的原因：開發組試過，CLAHE 會把底色的細紋也放大，
       找到的行從 149 降到 139、警報碼從 6/11 降到 3/11。

    5. 不強制反白
       10/9 的實驗（沒有拉對比、沒有選通道）裡，反白讓手機照片多找到約 10 行；但加上第 2、4 步之後，
       開發組比較「亮字就反白」和「不反白」：找到的行 149 對 148、警報碼都是 6/11、讀值對 26 對 29，反白沒有幫助。
       可能的原因是 Tesseract 5 讀某一行信心太低時，會自己把那一行反白再讀一次（tessedit_do_invert，預設開啟）。
       所以這裡不反白，只記下字是亮的還是暗的（params 的 text_is_bright），除錯時看得到。

    6. 四周補一圈底色（PADDING）
       Tesseract 要求字不能貼著圖的邊，否則邊上的字常被漏掉；補的是底色（中位數亮度），不是白色，避免多出一條假邊。

輸出 Rectified 會記下「轉正後的圖 → 原圖」的反矩陣，improved.py 用它把 OCR 的框映回原圖（screen.map_box_to_original）。
"""

from dataclasses import dataclass

import cv2
import numpy as np

from app.modules.evidence_ocr import screen

# 四個角往外擴的比例（每邊各 1%；開發組比較見檔案開頭第 1 點）
MARGIN_RATIO = 0.01
# 轉正後希望字有幾個像素高（開發組比較 24／32／40／48 後選 40，見檔案開頭第 1 點）
TARGET_CHAR_HEIGHT = 40
# 轉正後的寬度上下限：太小讀不出來；太大 Tesseract 很慢（字高已經固定，這個上限通常碰不到）
MIN_OUTPUT_WIDTH = 200
MAX_OUTPUT_WIDTH = 3000
# 選灰階通道時只看中間這個範圍（上下左右各去掉 10%），避開螢幕外殼
CHANNEL_CHECK_INNER = 0.10
# 雜訊標準差超過這個值才去雜訊（0～255 的灰階；開發組照片都在 3 以下）
NOISE_SIGMA_LIMIT = 8.0
# 對比拉伸用的百分位
STRETCH_LOW_PERCENT = 1
STRETCH_HIGH_PERCENT = 99
# 四周補的寬度（像素）
PADDING = 20
# 前處理的版本：參數或步驟改了就改版號，會寫進 model_version
PREPROCESS_VERSION = "pre-v3"


@dataclass
class Rectified:
    """
    轉正、增強後的圖，以及把座標映回原圖需要的資訊。

    image      給 Tesseract 讀的灰階圖（四周補了 PADDING）
    inverse    3×3 矩陣：「轉正後（不含 PADDING）的座標」→「原圖座標」
    params     這次實際用到的參數（放大倍率、選了哪個通道、有沒有去雜訊…），寫進結果方便追溯
    """
    image: np.ndarray
    inverse: np.ndarray
    params: dict


def expand_quad(quad: np.ndarray, ratio: float) -> np.ndarray:
    """以四邊形中心為準，往外擴大 ratio（每邊各擴 ratio，所以寬高各變成 1 + 2×ratio 倍）。"""
    center = quad.mean(axis=0)
    return (center + (quad - center) * (1 + 2 * ratio)).astype(np.float32)


def otsu_separation(gray: np.ndarray) -> float:
    """
    Otsu 分群後，兩群分得多開：η = 類間變異數 ÷ 總變異數（0～1，越大越好分）。
    字和底色對比越清楚，η 越接近 1。
    """
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    values = gray.astype(np.float32)
    bright, dark = values[binary > 0], values[binary == 0]
    if bright.size == 0 or dark.size == 0:
        return 0.0
    weight = bright.size / values.size
    between = weight * (1 - weight) * (bright.mean() - dark.mean()) ** 2
    return float(between / (values.var() + 1e-6))


def estimate_noise_sigma(gray: np.ndarray) -> float:
    """
    Immerkær（1996）的快速雜訊估計：σ ≈ √(π/2) × 平均|摺積結果| ÷ (6 × (寬−2) × (高−2))。
    這個 3×3 核在平滑區域和直線邊緣上的結果都接近 0，剩下的主要是雜訊，所以不會把字的邊緣當成雜訊。
    """
    kernel = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], dtype=np.float32)
    response = cv2.filter2D(gray.astype(np.float32), -1, kernel)
    height, width = gray.shape
    if height < 3 or width < 3:
        return 0.0
    total = np.abs(response[1:-1, 1:-1]).sum()
    return float(np.sqrt(np.pi / 2) * total / (6 * (width - 2) * (height - 2)))


def _pick_gray_channel(bgr: np.ndarray) -> tuple[np.ndarray, str]:
    """一般灰階和「最亮通道」挑 Otsu 分得比較開的那個（見檔案開頭第 2 點）。"""
    options = {"luminance": cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), "max_channel": bgr.max(axis=2)}
    height, width = bgr.shape[:2]
    top, left = int(height * CHANNEL_CHECK_INNER), int(width * CHANNEL_CHECK_INNER)
    inner = (slice(top, height - top), slice(left, width - left))
    name = max(options, key=lambda key: otsu_separation(options[key][inner]))
    return options[name], name


def _denoise_if_noisy(gray: np.ndarray) -> tuple[np.ndarray, float, bool]:
    """估計雜訊；太大才用 Non-Local Means 去雜訊（見檔案開頭第 3 點）。回傳 (圖, 雜訊估計, 有沒有去雜訊)。"""
    sigma = estimate_noise_sigma(gray)
    if sigma <= NOISE_SIGMA_LIMIT:
        return gray, sigma, False
    # h 是濾波強度，通常取雜訊標準差附近；7 是比對的小區塊大小、21 是搜尋範圍（OpenCV 建議值）
    return cv2.fastNlMeansDenoising(gray, None, h=float(sigma), templateWindowSize=7, searchWindowSize=21), sigma, True


def _stretch_contrast(gray: np.ndarray) -> np.ndarray:
    """線性對比拉伸：第 1 百分位 → 0、第 99 百分位 → 255（見檔案開頭第 4 點）。"""
    low, high = np.percentile(gray, [STRETCH_LOW_PERCENT, STRETCH_HIGH_PERCENT])
    if high - low < 1:
        return gray
    stretched = (gray.astype(np.float32) - low) * (255.0 / (high - low))
    return np.clip(stretched, 0, 255).astype(np.uint8)


def text_is_bright(gray: np.ndarray) -> bool:
    """字是不是比底色亮：Otsu 分兩群，占少數的那群是字（只記錄，不反白，見檔案開頭第 5 點）。"""
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return bool((binary > 0).mean() < 0.5)


def rectify(pixels: np.ndarray, quad: np.ndarray, char_height: float) -> Rectified:
    """
    把螢幕轉正、調整字高、增強，回傳給 Tesseract 讀的圖。步驟見檔案開頭。

    參數：
        pixels       原圖（BGR）
        quad         螢幕四個角（原圖座標，左上、右上、右下、左下；screen.find_screen 的結果）
        char_height  螢幕裡的字在原圖上大約幾像素高（screen.find_screen 量到的），用來決定放大倍率
    """
    expanded = expand_quad(quad, MARGIN_RATIO)
    quad_width, quad_height = screen.quad_size(expanded)
    scale = TARGET_CHAR_HEIGHT / max(char_height, 1.0)
    width = int(np.clip(round(quad_width * scale), MIN_OUTPUT_WIDTH, MAX_OUTPUT_WIDTH))
    height = max(int(round(width * quad_height / quad_width)), 1)
    matrix = screen.perspective_matrix(expanded, width, height)
    interpolation = cv2.INTER_CUBIC if width > quad_width else cv2.INTER_AREA
    # BORDER_REPLICATE：擴出去的部分如果超出原圖，用邊上的顏色補，不會出現一條黑邊被當成字
    warped = cv2.warpPerspective(pixels, matrix, (width, height), flags=interpolation,
                                 borderMode=cv2.BORDER_REPLICATE)

    gray, channel = _pick_gray_channel(warped)
    gray, noise_sigma, denoised = _denoise_if_noisy(gray)
    gray = _stretch_contrast(gray)
    background = int(np.median(gray))
    padded = cv2.copyMakeBorder(gray, PADDING, PADDING, PADDING, PADDING, cv2.BORDER_CONSTANT, value=background)

    return Rectified(
        image=padded,
        inverse=np.linalg.inv(matrix),
        params={"scale": round(float(width / quad_width), 4), "output_size": [width, height],
                "gray_channel": channel, "noise_sigma": round(noise_sigma, 2), "denoised": denoised,
                "text_is_bright": text_is_bright(gray), "margin_ratio": MARGIN_RATIO, "target_char_height": TARGET_CHAR_HEIGHT},
    )


def unpad_box(box: list[int]) -> list[int]:
    """OCR 在補過邊的圖上給的框，扣掉 PADDING，變成「轉正後（不含 PADDING）」的座標。"""
    return [box[0] - PADDING, box[1] - PADDING, box[2] - PADDING, box[3] - PADDING]
