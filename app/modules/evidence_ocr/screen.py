"""
M2 改良版第一段：在照片裡找出設備螢幕、轉正（透視校正），以及把框映回原圖（docs/02 第 3 節第 3 點、第 7.2 節第 1 點）。

在整體流程中的位置：

    improved.py 拿到照片 → 【這個檔案：找螢幕四個角】 → quality.py 判斷品質 → preprocess.py 轉正、增強 → OCR

為什麼要先找螢幕（10/9 實驗的結論，見工作紀錄「手機照片找不到字的原因」）：
    Tesseract 會用「整張照片」決定一個黑白門檻（Otsu 法）。手機照片裡房間比螢幕亮時，門檻落在螢幕底色以下，
    底色和字一起變白、字就消失。開發組 15 張手機照片，只把螢幕裁出來，找到的行就從 32 → 72 / 105。
    所以改良版的第一步是自動找螢幕；實驗當時用的是標註的四個角（偷看答案），這裡改成程式自己找。

找螢幕的方法（全部是 OpenCV 的傳統影像處理，不用神經網路、不用雲端）：

    1. 產生候選四邊形（_candidate_quads）
       螢幕在照片裡是一塊「邊界清楚的四邊形」。用兩種方式把照片切成區塊，再把每個區塊的外形近似成四邊形：
         a. 多層門檻：從暗到亮試很多個灰階門檻（16、28、…、244），每個門檻都試「比門檻亮」和「比門檻暗」兩種。
            螢幕底色跟周圍亮度不同，總會有某個門檻把螢幕整塊切出來（不管房間比螢幕亮還是暗）。
         b. Canny 邊緣偵測：找亮度突然變化的線（螢幕邊框），用三組敏感度，再把斷掉的線稍微加粗接起來。
       每個區塊取「凸包」（把凹進去的地方補平，例如字造成的缺口），再用 approxPolyDP（Douglas-Peucker 演算法）
       把外形簡化成多邊形，剛好 4 個角的才留下。

    2. 去掉重複的候選（_drop_duplicates）
       同一個螢幕會被很多門檻重複找到。兩個四邊形重疊超過 90%（IoU）就只留一個，後面計分比較快。

    3. 幫每個候選打分數：裡面「像一排排字」的小區塊有幾個（count_text_marks）
       把候選四邊形轉正成固定寬度的小圖，用 Otsu 黑白化，數「大小像字、而且跟左右的字排成一排」的區塊。
       - 字的高度要在小圖高度的 3%～15%：比螢幕大很多的候選（整面牆）裡字會太小，比螢幕小的候選（只框到一行）字會太大，
         都會被扣分，所以分數最高的通常剛好是螢幕。
       - 要「排成一排」：同一個高度附近（包含自己）至少有 4 個大小差不多的區塊。窗簾的紋路、雜訊通常不會這麼整齊。
       計分用的是長邊 1600 像素的縮圖，不是原圖：原圖（4032×3024）上布料的細紋、相機雜訊會被當成很多小字，
       開發組試過用原圖計分，15 張手機照片有 8 張挑到完全不對的地方（跟標註的螢幕重疊 0）；1600 像素時字還看得清楚、細紋已經糊掉。

    4. 挑選（find_screen）
       取分數最高的；分數在最高分 95% 以內的，挑面積最小的那個（同樣包含所有字時，框得越緊，越少房間的亮度干擾）。
       最高分太低（少於 MIN_TEXT_MARKS 個像字的區塊）就當成「找不到螢幕」，screen_region 回 None（契約第 4.2 節）。

限制（誠實說明）：
    - 螢幕在照片裡很小（開發組 003、012、015 只占整張的 0.6%～1%）時，挑到的四邊形可能只框到螢幕的一部分或多框一圈。
    - 這是「找四邊形」的方法，曲面螢幕或螢幕被手指擋住一角時會不準。找不到或找錯時，用人工框選螢幕
      （check_manual_region、screen_from_region；第 6 步的人工降級）。
    - 參數（門檻間隔、3%～15%、95%）是看開發組（development）調的；驗證組和鎖定測試組沒有拿來調。
"""

from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from app.modules.evidence_ocr import screen_lines

# 找螢幕方法的版本：方法或參數改了就改版號，會寫進 model_version
SCREEN_VERSION = "screen-v2"

# ---- 參數（看開發組調的；改了要重跑評估）----

# 產生候選時先把照片縮到長邊 800 像素：找輪廓不需要細節，縮小後快很多（手機照片 4032 → 800，像素少 25 倍）
DETECT_LONG_SIDE = 800
# 計分時用的照片長邊：太大會把布紋、雜訊算成字，太小會讓遠拍螢幕裡的字糊掉（見檔案開頭第 3 點）
SCORE_LONG_SIDE = 1600
# 計分時把候選四邊形轉正成這個寬度（像素）。字大約是寬度的 1/20～1/40，480 寬時字約 10～20 像素高，數得出來
SCORE_WARP_WIDTH = 480
# 多層門檻：從 16 到 244，每 12 一層
THRESHOLD_LEVELS = range(16, 250, 12)
# Canny 邊緣偵測的三組（低門檻, 高門檻）：由敏感到遲鈍，照片對比高低不同時至少一組合用
CANNY_SETTINGS = ((20, 60), (40, 120), (80, 200))
# approxPolyDP 簡化外形時容許的誤差（周長的幾 %），由小到大試，第一個變成 4 個角的就用
POLYGON_EPSILONS = (0.01, 0.02, 0.03, 0.05)
# 候選至少要占照片的 0.3%（再小的區塊就算是螢幕，字也小到讀不出來）
MIN_AREA_RATIO = 0.003
# 兩個候選重疊超過這個比例（IoU）就當成同一個
DUPLICATE_IOU = 0.9
# 「像字」的區塊：高度占轉正後小圖高度的範圍
MARK_MIN_HEIGHT_RATIO = 0.03
MARK_MAX_HEIGHT_RATIO = 0.15
# 同一排（包含自己）至少要有幾個大小差不多的區塊，才算「排成一排的字」
MARK_MIN_NEIGHBORS = 4
# 分數在最高分的這個比例以內，就挑面積最小的
NEAR_BEST_RATIO = 0.95
# 最高分少於這個數字，就當成找不到螢幕（一行「ALARM E07」就有 8 個字）
MIN_TEXT_MARKS = 8

# ---- screen-v2：用「轉正後文字是否端正」挑候選（見檔案開頭第 5 點；看開發組定的）----

# 轉正後文字行的傾斜角、字的剪切角，都要在 ±3 度以內才算「端正」。
# 開發組：正確的候選在 ±1.5 度以內，一條邊斜掉的候選剪切角 4～19 度；上限設 2～4 度結果都一樣（14/15）
MAX_TEXT_TILT = 3.0
MAX_TEXT_SHEAR = 3.0
# 字的外框離轉正後小圖的邊不到 2 像素，算「被四邊形切到」
TOUCH_MARGIN = 2
# 平場校正估計背景亮度用的高斯模糊 σ：圖高的 8%（比字大很多、比反光帶小）
FLAT_FIELD_SIGMA_RATIO = 0.08
# 高斯模糊的 σ 到這個值以上改用 FFT 計算（gaussian_blur）。小核時 cv2.GaussianBlur 本來就快、FFT 反而慢；
# 量測（寬 480 的圖）：σ≈24 時兩者差不多，σ≈60 時 FFT 快約 1.6 倍。這個值是先定的，沒有依開發組的辨識結果調。
FFT_MIN_SIGMA = 30.0
# 直線候選去重複：四個角都在螢幕對角線的 1% 以內，算同一個
DUPLICATE_CORNER_RATIO = 0.01


@dataclass
class TextMarks:
    """一個區域裡「像一排排字」的區塊統計（count_text_marks 的結果）。"""
    count: int = 0                      # 像字、而且排成一排的區塊數
    median_height: float = 0.0          # 這些區塊的高度中位數（在被數的那張圖上，像素）
    boxes: list[tuple[int, int, int, int]] = field(default_factory=list)    # 每個區塊的 (x, y, 寬, 高)
    mask: np.ndarray | None = field(default=None, repr=False)               # 找到這些區塊的黑白圖（字是白色）


@dataclass
class ScreenResult:
    """
    找螢幕的結果。

    quad              螢幕四個角（原圖座標，左上、右上、右下、左下），找不到時是 None
    text_marks        螢幕裡像字的區塊數（找不到時是全圖最好的那個候選的分數，給品質檢查參考）
    char_height       螢幕裡字的高度，換算成「原圖像素」；之後用來決定要放大多少倍、判斷字是不是太小
    candidates        總共評估了幾個候選四邊形（除錯、報告用）
    seed              screen-v1 的結果（screen-v2 的起點）。品質檢查一律在這個區域上量：品質門檻是用 screen-v1 的區域
                      在開發組定的，換成 screen-v2 的四邊形，同一張照片量到的銳利度、反光比例會不一樣（見檔案開頭第 5 點）。
                      screen-v1 自己的結果沒有 seed（None）。
    """
    quad: np.ndarray | None
    text_marks: int
    char_height: float
    candidates: int
    seed: "ScreenResult | None" = None


def order_corners(points: np.ndarray) -> np.ndarray:
    """
    把 4 個點排成「左上、右上、右下、左下」的順序（契約 screen_region 和透視轉換都要固定順序）。

    方法：左上角的 x+y 最小、右下角的 x+y 最大；右上角的 y−x 最小、左下角的 y−x 最大。
    螢幕沒有轉超過 45 度時都成立（手機拍照不會把螢幕拍成菱形）。
    """
    pts = np.asarray(points, dtype=np.float32).reshape(4, 2)
    total = pts.sum(axis=1)
    diff = pts[:, 1] - pts[:, 0]
    return np.array([pts[np.argmin(total)], pts[np.argmin(diff)], pts[np.argmax(total)], pts[np.argmax(diff)]],
                    dtype=np.float32)


def quad_size(quad: np.ndarray) -> tuple[float, float]:
    """四邊形「轉正後」的寬和高：上下兩邊取長的當寬、左右兩邊取長的當高（不讓轉正後的字被壓扁）。"""
    tl, tr, br, bl = quad
    width = max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))
    height = max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))
    return float(width), float(height)


def perspective_matrix(quad: np.ndarray, width: int, height: int) -> np.ndarray:
    """
    透視轉換矩陣（3×3 的單應矩陣 homography）：把照片裡的四邊形 quad 對應到 width×height 的長方形。
    cv2.getPerspectiveTransform 用 4 組對應點解出 8 個未知數；斜拍的螢幕（近大遠小）就是靠它拉回長方形。
    """
    target = np.array([[0, 0], [width, 0], [width, height], [0, height]], dtype=np.float32)
    return cv2.getPerspectiveTransform(quad.astype(np.float32), target)


def polygon_iou(quad_a: np.ndarray, quad_b: np.ndarray) -> float:
    """
    兩個凸四邊形的重疊比例 IoU（交集面積 ÷ 聯集面積）。
    用 cv2.intersectConvexConvex 直接算多邊形交集，不用畫遮罩，候選很多時也很快。
    """
    inter, _ = cv2.intersectConvexConvex(quad_a.astype(np.float32), quad_b.astype(np.float32))
    union = cv2.contourArea(quad_a) + cv2.contourArea(quad_b) - inter
    return float(inter / union) if union > 0 else 0.0


def count_text_marks(gray: np.ndarray) -> TextMarks:
    """
    數一張灰階圖裡「像一排排字」的區塊（找螢幕的分數，也給品質檢查判斷「有沒有字」）。

    做法：
      1. 先用 3×3 高斯模糊去掉單一像素的雜訊，再用 Otsu 法自動決定黑白門檻
         （Otsu：找一個門檻，讓「比門檻亮」和「比門檻暗」兩群像素各自最集中；只看這張小圖，不受房間亮度影響）。
      2. 字可能是亮字暗底，也可能是暗字亮底，所以兩種都試，取數到比較多的那種。
      3. connectedComponentsWithStats 把相連的白色像素算成一個區塊，拿到每個區塊的位置和大小。
      4. 留下「像字」的：高度在圖高的 3%～15%、寬度不超過高度的 1.5 倍、筆畫至少占外框的 15%（不是空心大框）。
      5. 再留下「排成一排」的：中心高度差在字高的 40% 以內、字高差在 25% 以內的區塊，包含自己至少 4 個。
    """
    height = gray.shape[0]
    blurred = cv2.GaussianBlur(gray, (3, 3), 0)
    _, binary = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    best = TextMarks()
    for mask in (binary, 255 - binary):
        _, _, stats, centers = cv2.connectedComponentsWithStats(mask, connectivity=8)
        stats, centers = stats[1:], centers[1:]             # 第 0 個是背景
        heights, widths, areas = stats[:, cv2.CC_STAT_HEIGHT], stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_AREA]
        looks_like_char = ((heights >= MARK_MIN_HEIGHT_RATIO * height) & (heights <= MARK_MAX_HEIGHT_RATIO * height)
                           & (widths <= 1.5 * heights) & (areas >= 0.15 * heights * widths))
        index = np.flatnonzero(looks_like_char)
        if index.size == 0:
            continue
        ys, hs = centers[index, 1], heights[index].astype(np.float32)
        # 每個區塊跟所有區塊比：中心高度接近、字高接近的有幾個（包含自己）
        same_row = ((np.abs(ys[:, None] - ys[None, :]) < 0.4 * hs[:, None])
                    & (np.abs(hs[:, None] - hs[None, :]) < 0.25 * hs[:, None])).sum(axis=1)
        in_row = index[same_row >= MARK_MIN_NEIGHBORS]
        if in_row.size > best.count:
            best = TextMarks(count=int(in_row.size), median_height=float(np.median(heights[in_row])),
                             boxes=[tuple(int(v) for v in stats[i, :4]) for i in in_row], mask=mask)
    return best


@dataclass
class TextGeometry:
    """
    轉正後的圖裡，文字「端不端正」（measure_text_geometry 的結果）。

    count          像字、排成一排的區塊數（count_text_marks）
    median_height  字高的中位數（像素）
    tilt           文字行的傾斜角（度）：0 是水平；正的是往右下斜
    shear          字的剪切角（度）：0 是直立；正的是上面往右偏（像斜體）
    touching       外框貼著圖邊的字有幾個（四邊形切到字）
    """
    count: int = 0
    median_height: float = 0.0
    tilt: float = 0.0
    shear: float = 0.0
    touching: int = 0


def flat_field(gray: np.ndarray, sigma: float | None = None, fast: bool = False) -> np.ndarray:
    """
    平場校正（flat-field correction）：把大範圍的亮度變化（反光帶、漸層）減掉，只留下字這種小尺度的細節。

    做法：用很大的高斯模糊（σ，預設是圖高的 FLAT_FIELD_SIGMA_RATIO）估計每個位置的「背景亮度」，原圖減掉它，
    再用第 1～99 百分位線性拉回 0～255。字比 σ 小很多，模糊後幾乎消失，所以不會被當成背景減掉；
    反光帶比 σ 大，會被估計成背景、減掉。之後黑白化用同一個門檻，反光帶裡的字也找得到（開發組 PHONE-008）。

    fast：模糊改用 FFT 算（gaussian_blur），只給找螢幕的候選計分用（scoring_views）。
        預設 False＝cv2.GaussianBlur。讀字前的平場校正（preprocess.py）一定要用預設：FFT 只有浮點誤差，
        但送給 Tesseract 的圖只要少數像素差 1，讀出來的字就可能不同（2026-10-10 開發組 PHONE-008 的 OAD 因此沒讀到）。
    """
    sigma = sigma if sigma is not None else FLAT_FIELD_SIGMA_RATIO * gray.shape[0]
    return _stretch(_remove_background(gray, sigma, fast))


def _remove_background(gray: np.ndarray, sigma: float, fast: bool = False) -> np.ndarray:
    """
    平場校正的第一步：原圖減掉高斯模糊估計的背景亮度，回傳浮點數的「細節」（可正可負）。

    試過「縮小 σ/4 倍再模糊、放大回來」的近似（影像金字塔）來加速，但開發組 PHONE-003、008 挑到的框
    角度誤差從 0.5、0.2 度變成 3.5、5.0 度：傾斜角、剪切角對背景估計很敏感，所以用直接的高斯模糊。
    速度改靠 screen_lines.MAX_CANDIDATES 限制候選數；找螢幕時（fast=True）大 σ 的模糊再改用 FFT 計算。
    """
    image = gray.astype(np.float32)
    sigma = max(3.0, sigma)
    return image - (gaussian_blur(image, sigma) if fast else cv2.GaussianBlur(image, (0, 0), sigma))


def gaussian_blur(image: np.ndarray, sigma: float) -> np.ndarray:
    """
    跟 cv2.GaussianBlur(image, (0, 0), sigma) 同一個運算（float32 圖），σ 大時改用 FFT 算，比較快。

    為什麼（2026-10-10）：開發組手機照找螢幕 65% 的時間花在每個候選的平場校正；候選轉正後常是直長形（PHONE-013
    平均高 754 像素），σ＝圖高的 8% ≈ 60，核寬約 480，一次模糊 50～70 毫秒，乘上幾十個候選就要好幾秒。
    卷積用 FFT 算，時間幾乎不隨核寬增加。

    怎麼保證結果一樣：用跟 OpenCV 相同的核（float 圖的核寬 round(σ×8+1)|1、cv2.getGaussianKernel）和相同的邊界補法
    （BORDER_REFLECT_101，先補邊再卷積），先水平、再垂直各做一次一維卷積（高斯核可以拆成兩個方向）。
    差別只有浮點誤差（< 0.001）；開發組 70 張找到的螢幕框完全一樣（工作紀錄「找螢幕加速」）。
    """
    if sigma < FFT_MIN_SIGMA:
        return cv2.GaussianBlur(image, (0, 0), sigma)
    ksize = int(round(sigma * 8 + 1)) | 1          # OpenCV 對 float 圖自動算核寬的公式
    kernel = cv2.getGaussianKernel(ksize, sigma, cv2.CV_32F).ravel()
    pad = ksize // 2
    padded = cv2.copyMakeBorder(image.astype(np.float32), pad, pad, pad, pad, cv2.BORDER_REFLECT_101)
    height, width = image.shape[:2]
    rows = _convolve_rows(padded, kernel, keep=width)                       # 水平方向
    return np.ascontiguousarray(_convolve_rows(np.ascontiguousarray(rows.T), kernel, keep=height).T)   # 垂直方向


def _convolve_rows(image: np.ndarray, kernel: np.ndarray, keep: int) -> np.ndarray:
    """
    每一列各自跟 kernel 做一維卷積（用 cv2.dft 逐列轉換），回傳每列前 keep 個「完整重疊」的結果。
    image 已經左右各補了 len(kernel)//2，所以第 j 個輸出剛好是以原圖第 j 欄為中心的加權和。
    """
    size = cv2.getOptimalDFTSize(image.shape[1] + kernel.size - 1)      # 補到 FFT 算得快的長度，避免循環卷積繞回來
    rows = np.zeros((image.shape[0], size), np.float32)
    rows[:, :image.shape[1]] = image
    weights = np.zeros((1, size), np.float32)
    weights[0, :kernel.size] = kernel
    spectrum = cv2.mulSpectrums(cv2.dft(rows, flags=cv2.DFT_ROWS | cv2.DFT_COMPLEX_OUTPUT),
                                np.repeat(cv2.dft(weights, flags=cv2.DFT_ROWS | cv2.DFT_COMPLEX_OUTPUT),
                                          image.shape[0], axis=0), cv2.DFT_ROWS)
    full = cv2.idft(spectrum, flags=cv2.DFT_ROWS | cv2.DFT_SCALE | cv2.DFT_REAL_OUTPUT)
    return full[:, kernel.size - 1: kernel.size - 1 + keep]


def _stretch(detail: np.ndarray) -> np.ndarray:
    """平場校正的第二步：細節用第 1～99 百分位線性拉回 0～255。"""
    low, high = np.percentile(detail, [1, 99])
    return np.clip((detail - low) * 255.0 / max(float(high - low), 1e-6), 0, 255).astype(np.uint8)


def _group_rows(centers: np.ndarray, char_height: float) -> list[np.ndarray]:
    """把字依中心高度分行：由上到下排序，跟上一個字的中心高度差不到字高一半，算同一行。"""
    order = np.argsort(centers[:, 1])
    rows, current = [], [order[0]]
    for index in order[1:]:
        if centers[index, 1] - centers[current[-1], 1] < 0.5 * char_height:
            current.append(index)
        else:
            rows.append(np.array(current))
            current = [index]
    rows.append(np.array(current))
    return rows


def measure_text_geometry(gray: np.ndarray) -> TextGeometry:
    """
    量轉正後的圖裡，文字行有沒有斜、字有沒有變斜體（screen-v2 挑候選用，見檔案開頭第 5 點）。

    1. 字：count_text_marks 找到的「像字、排成一排」的區塊。
    2. 文字行傾斜角：字依中心高度分行；每行 MARK_MIN_NEIGHBORS 個字以上，用最小平方法擬合「中心 y 對 x」的直線，
       斜率換成角度；取各行的中位數。四邊形的上下兩條邊方向錯了，轉正後整行字就會斜。
    3. 字的剪切角：每個字的黑白小圖算二階中心矩（image moments）μ11 和 μ02。
       μ11 ÷ μ02 是「y 每往下 1 像素，筆畫的 x 平均偏多少」：直立的字接近 0；斜體（上面往右偏）時 x 隨 y 往下而變小，
       μ11 是負的。所以剪切角＝−arctan(μ11 ÷ μ02)，斜體是正的。取所有字的中位數（個別字像 7、/ 本身就有斜筆畫）。
       這跟手寫數字辨識常用的「用影像矩去斜」（deskew）是同一個量。四邊形的左右兩條邊方向錯了，轉正後字就會變斜體。
    4. 碰到邊的字：外框離圖邊不到 TOUCH_MARGIN 像素（四邊形切過字）。
    """
    marks = count_text_marks(gray)
    if marks.count == 0:
        return TextGeometry()
    boxes = np.array(marks.boxes, np.float64)                  # 每列 (x, y, 寬, 高)
    centers = boxes[:, :2] + boxes[:, 2:] / 2

    tilts = [np.degrees(np.arctan(np.polyfit(centers[row, 0], centers[row, 1], 1)[0]))
             for row in _group_rows(centers, marks.median_height) if len(row) >= MARK_MIN_NEIGHBORS]

    shears = []
    for x, y, w, h in boxes.astype(int):
        moments = cv2.moments(marks.mask[y:y + h, x:x + w], binaryImage=True)
        if moments["mu02"] > 1e-6:
            shears.append(-np.degrees(np.arctan(moments["mu11"] / moments["mu02"])))

    height, width = gray.shape
    touching = ((boxes[:, 0] <= TOUCH_MARGIN) | (boxes[:, 1] <= TOUCH_MARGIN)
                | (boxes[:, 0] + boxes[:, 2] >= width - TOUCH_MARGIN)
                | (boxes[:, 1] + boxes[:, 3] >= height - TOUCH_MARGIN))
    return TextGeometry(count=marks.count, median_height=marks.median_height,
                        tilt=float(np.median(tilts)) if tilts else 0.0,
                        shear=float(np.median(shears)) if shears else 0.0, touching=int(touching.sum()))


def _resize_long_side(pixels: np.ndarray, long_side: int) -> tuple[np.ndarray, float]:
    """縮放到長邊 long_side 像素（只縮小、不放大），回傳 (縮放後的圖, 縮放倍率)。INTER_AREA 縮小時最不會產生鋸齒。"""
    scale = min(1.0, long_side / max(pixels.shape[:2]))
    if scale == 1.0:
        return pixels, 1.0
    return cv2.resize(pixels, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), scale


def _quad_from_contour(contour: np.ndarray) -> np.ndarray | None:
    """把一個區塊的外形近似成 4 個角；做不到（例如圓形、L 形）就回 None。"""
    hull = cv2.convexHull(contour)
    perimeter = cv2.arcLength(hull, True)
    for epsilon in POLYGON_EPSILONS:
        approx = cv2.approxPolyDP(hull, epsilon * perimeter, True)
        if len(approx) == 4:
            return order_corners(approx)
    return None


def _candidate_quads(small_bgr: np.ndarray) -> list[np.ndarray]:
    """產生候選四邊形（座標是 small_bgr 的座標）。做法見檔案開頭第 1 點。"""
    gray = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2GRAY)
    min_area = MIN_AREA_RATIO * gray.shape[0] * gray.shape[1]
    masks = []
    smooth = cv2.GaussianBlur(gray, (5, 5), 0)
    close_kernel = np.ones((5, 5), np.uint8)
    for level in THRESHOLD_LEVELS:
        for mask in (smooth > level, smooth <= level):
            # 閉運算（先膨脹再侵蝕）：把螢幕裡的字造成的小洞補起來，螢幕才會是完整的一塊
            masks.append(cv2.morphologyEx(mask.astype(np.uint8) * 255, cv2.MORPH_CLOSE, close_kernel))
    light_blur = cv2.GaussianBlur(gray, (3, 3), 0)
    for low, high in CANNY_SETTINGS:
        edges = cv2.Canny(light_blur, low, high)
        masks.append(cv2.dilate(edges, np.ones((3, 3), np.uint8)))      # 加粗，把斷掉的邊接起來
    quads = []
    for mask in masks:
        # RETR_LIST：外框裡面的框也要（螢幕在螢幕外殼裡、面板在螢幕裡）
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            if cv2.contourArea(cv2.convexHull(contour)) < min_area:
                continue
            quad = _quad_from_contour(contour)
            if quad is not None and cv2.contourArea(quad) >= min_area and cv2.isContourConvex(quad):
                quads.append(quad)
    return quads


def _drop_duplicates(quads: list[np.ndarray]) -> list[np.ndarray]:
    """重疊超過 DUPLICATE_IOU 的只留一個（先留大的）。這就是物件偵測常用的「非極大值抑制」（NMS）的簡化版。"""
    kept: list[np.ndarray] = []
    for quad in sorted(quads, key=lambda q: -cv2.contourArea(q)):
        if all(polygon_iou(quad, other) < DUPLICATE_IOU for other in kept):
            kept.append(quad)
    return kept


def warp_quad(image: np.ndarray, quad: np.ndarray, width: int) -> np.ndarray | None:
    """把 quad 轉正成寬 width 的長方形（高度照四邊形的長寬比）。太細長（不可能是螢幕）回 None。"""
    quad_width, quad_height = quad_size(quad)
    if quad_width < 8 or quad_height < 8:
        return None
    height = int(round(width * quad_height / quad_width))
    if height < 20 or height > width * 3:
        return None
    return cv2.warpPerspective(image, perspective_matrix(quad, width, height), (width, height))


def _find_by_regions(pixels: np.ndarray) -> ScreenResult:
    """screen-v1 的找法（檔案開頭第 1～4 點）：從區塊外形近似四邊形，挑裡面字最多的。screen-v2 拿它當起點和備案。"""
    small, small_scale = _resize_long_side(pixels, DETECT_LONG_SIDE)
    score_image, score_scale = _resize_long_side(pixels, SCORE_LONG_SIDE)
    score_gray = cv2.cvtColor(score_image, cv2.COLOR_BGR2GRAY)

    scored = []         # (分數, 面積, 原圖座標的四邊形, TextMarks)
    quads = _drop_duplicates(_candidate_quads(small))
    for quad in quads:
        warped = warp_quad(score_gray, quad * (score_scale / small_scale), SCORE_WARP_WIDTH)
        if warped is None:
            continue
        marks = count_text_marks(warped)
        original_quad = quad / small_scale
        scored.append((marks.count, cv2.contourArea(original_quad), original_quad, marks))
    if not scored:
        return ScreenResult(quad=None, text_marks=0, char_height=0.0, candidates=len(quads))

    best_count = max(item[0] for item in scored)
    near_best = [item for item in scored if item[0] >= NEAR_BEST_RATIO * best_count]
    count, _, quad, marks = min(near_best, key=lambda item: item[1])
    # 字高從「計分小圖」換算回原圖：小圖寬 SCORE_WARP_WIDTH 對應原圖上的四邊形寬
    char_height = marks.median_height * quad_size(quad)[0] / SCORE_WARP_WIDTH
    if count < MIN_TEXT_MARKS:
        return ScreenResult(quad=None, text_marks=count, char_height=char_height, candidates=len(quads))
    return ScreenResult(quad=order_corners(quad), text_marks=count, char_height=char_height, candidates=len(quads))


def _drop_near_duplicates(quads: list[np.ndarray], tolerance: float) -> list[np.ndarray]:
    """四個角都在 tolerance 像素以內的四邊形只留第一個（直線組合常產生幾乎一樣的候選，先去掉再計分比較快）。"""
    kept: list[np.ndarray] = []
    seen: set[tuple[int, ...]] = set()
    for quad in quads:
        key = tuple(np.round(np.asarray(quad).flatten() / tolerance).astype(int))
        if key not in seen:
            seen.add(key)
            kept.append(quad)
    return kept


def _is_upright(geometry: TextGeometry) -> bool:
    """轉正後字夠多、文字行是水平的、字是直立的、沒有字被切到。"""
    return (geometry.count >= MIN_TEXT_MARKS and abs(geometry.tilt) <= MAX_TEXT_TILT
            and abs(geometry.shear) <= MAX_TEXT_SHEAR and geometry.touching == 0)


def find_screen(pixels: np.ndarray) -> ScreenResult:
    """
    在照片裡找設備螢幕，回傳四個角（原圖座標）。方法見檔案開頭（screen-v2：第 5 點）。

    參數 pixels：OpenCV 的 BGR 陣列（已依 EXIF 轉正，image_files.decode_image 的結果）。
    """
    seed = _find_by_regions(pixels)
    if seed.quad is None:
        return seed                 # 連起點都找不到（空白、無關的照片）：照 screen-v1 的結果，品質檢查的判斷不變

    diagonal = float(np.linalg.norm(seed.quad[2] - seed.quad[0]))
    line_quads = [candidate.quad for candidate in screen_lines.find_line_quads(pixels, seed.quad)]
    candidates = _drop_near_duplicates([seed.quad, *line_quads], tolerance=max(DUPLICATE_CORNER_RATIO * diagonal, 1.0))
    upright = []        # (四邊形, 文字幾何)
    for quad, view in zip(candidates, scoring_views(pixels, candidates)):
        if view is None:
            continue
        geometry = measure_text_geometry(view)
        if _is_upright(geometry):
            upright.append((quad, geometry))
    total = seed.candidates + len(candidates)
    if not upright:
        # 沒有一個候選轉正後是端正的：退回 screen-v1 的結果（不會比以前差）
        return ScreenResult(quad=seed.quad, text_marks=seed.text_marks, char_height=seed.char_height,
                            candidates=total, seed=seed)

    # 字數在最高的 NEAR_BEST_RATIO 以內的，挑面積最小的（跟 screen-v1 一樣：同樣包含所有字時，框得越緊越好）
    best_count = max(geometry.count for _, geometry in upright)
    near_best = [item for item in upright if item[1].count >= NEAR_BEST_RATIO * best_count]
    quad, geometry = min(near_best, key=lambda item: cv2.contourArea(item[0].astype(np.float32)))
    char_height = geometry.median_height * quad_size(quad)[0] / SCORE_WARP_WIDTH
    return ScreenResult(quad=order_corners(quad), text_marks=geometry.count, char_height=char_height,
                        candidates=total, seed=seed)


def scoring_views(pixels: np.ndarray, quads: list[np.ndarray]) -> list[np.ndarray | None]:
    """
    每個候選四邊形「計分用的影像」：轉正成寬 SCORE_WARP_WIDTH 的小圖，再各自做平場校正（太細長、不可能是螢幕的回 None）。

    平場校正一定要在每個候選轉正「之後」各自做：如果先在整個範圍做，旁邊亮窗戶的亮光會透過大範圍模糊「滲」進螢幕的
    背景估計，螢幕靠窗那一側減完變成一大片暗邊，字被淹沒（開發組 PHONE-008：方向正確的框，整個範圍一起做時數到 0 個字，
    各自做時 46 個字）。各自做原本很慢（開發組最慢一張 8 秒），所以 _remove_background 用縮小再模糊的方式加速。
    """
    score_image, score_scale = _resize_long_side(pixels, SCORE_LONG_SIDE)
    gray = cv2.cvtColor(score_image, cv2.COLOR_BGR2GRAY)
    views = []
    for quad in quads:
        warped = warp_quad(gray, quad * score_scale, SCORE_WARP_WIDTH)
        views.append(None if warped is None else flat_field(warped, fast=True))   # 只有計分用 FFT（見 flat_field）
    return views


# ---------------------------------------------------------------------------
# 人工框選螢幕（docs/02 第 7.2 節第 1 點「螢幕區域定位／人工框選備援」、第 10 節；組長 10/10）
# 自動找不到螢幕（或找錯）時，使用者在覆核頁點出螢幕四個角，辨識改用這個範圍。
# ---------------------------------------------------------------------------

# 框太小就不可能是讀得出字的螢幕：面積至少占照片 0.1%，而且每一邊至少 20 像素。
# 原本是 1%（沒有依據），開發組手機照片的螢幕最小只占 0.6% 左右（PHONE-003、012 等），合法的框會被擋下（組長 10/11 後修正）
MANUAL_MIN_AREA_RATIO = 0.001
MANUAL_MIN_SIDE = 20

MANUAL_REGION_MESSAGES = {
    "bad_shape": "螢幕範圍要剛好 4 個點，每個點是 [x, y] 兩個數字",
    "outside_image": "螢幕範圍的點超出照片範圍，請在照片裡面點",
    "not_convex": "四個點連不成正常的四邊形（有點重疊、三點在一直線上或凹進去），請重新點螢幕的四個角",
    "too_small": "框的範圍太小，請框出整個螢幕",
}


class ManualRegionError(ValueError):
    """人工框的四個角不合格。reason 是代號（MANUAL_REGION_MESSAGES 的 key），message 是給使用者看的說明。"""

    def __init__(self, reason: str):
        self.reason = reason
        self.message = MANUAL_REGION_MESSAGES[reason]
        super().__init__(self.message)


def order_quad(points: Any) -> np.ndarray:
    """
    人工框的四個角排序（組長 10/11）：先沿外框排好四個頂點，再決定起點和方向。回傳 float32 的 4×2 陣列。

      1. 沿外框排：以四點的重心為中心，照角度由小到大排（圖片座標 y 往下，角度變大＝畫面上順時針）。
         凸四邊形不管使用者從哪個角開始、照什麼順序點（連成交叉也一樣），排出來都是沿著外框的順序。
      2. 起點：四條邊裡「中點最高」的那條邊（中點 y 最小；一樣高時取中點比較左的）當成上邊，從它的左端開始，順時針：
         排出來是「左上、右上、右下、左下」（screen_region、透視轉換都用這個順序）。

    為什麼不用 order_corners（x+y 最小當左上角）：螢幕轉 45 度左右時，兩個角的 x+y 一樣，
    會挑到同一個點兩次，合法的凸四邊形被誤擋（組長測到 [[640,180],[940,480],[640,780],[340,480]]）。
    自動找螢幕仍用 order_corners（它的候選本來就不會轉這麼多），這裡只用在人工框選；檢查和轉正用同一個排序。
    限制：螢幕轉超過 45 度時，「哪一邊是上邊」只能照畫面上最高的那條邊決定，轉正後的字可能是側的。
    """
    pts = np.asarray(points, dtype=np.float64).reshape(4, 2)
    center = pts.mean(axis=0)
    ordered = pts[np.argsort(np.arctan2(pts[:, 1] - center[1], pts[:, 0] - center[0]), kind="stable")]
    mids = [((ordered[i] + ordered[(i + 1) % 4]) / 2) for i in range(4)]
    top = min(range(4), key=lambda i: (mids[i][1], mids[i][0]))
    return np.roll(ordered, -top, axis=0).astype(np.float32)


def _is_strictly_convex(quad: np.ndarray) -> bool:
    """
    排好的四邊形是不是「嚴格凸」：每個轉角都往同一個方向轉（外積都大於 0），而且四點都不一樣。
    有點重疊、三點在一直線上（外積 0）、凹進去（有一個外積是負的）都不算。
    """
    q = quad.astype(np.float64)
    crosses = [np.cross(q[(i + 1) % 4] - q[i], q[(i + 2) % 4] - q[(i + 1) % 4]) for i in range(4)]
    return all(cross > 0 for cross in crosses)


def check_manual_region(points: Any, width: int, height: int) -> np.ndarray:
    """
    檢查使用者框的四個角，回傳排好順序（左上、右上、右下、左下）的四邊形。不合格丟 ManualRegionError。

    檢查順序：
      1. 剛好 4 個 [x, y]，都是正常的數字
      2. 每個點都在照片裡（0 ≤ x ≤ 寬、0 ≤ y ≤ 高；剛好在邊上可以，近拍時螢幕會貼到照片邊緣）
      3. 沿外框排序（order_quad）：使用者從哪個角開始、照什麼順序點都可以。
         排好後要是嚴格凸四邊形（_is_strictly_convex）；有點重疊、三點在一直線上、凹四邊形 → 擋下
      4. 面積至少占照片 MANUAL_MIN_AREA_RATIO、每一邊至少 MANUAL_MIN_SIDE 像素
    """
    try:
        pts = np.asarray(points, dtype=np.float64)
    except (TypeError, ValueError):                 # 不是數字（例如 "x"）、每個點的數字個數不一樣、根本不是清單
        raise ManualRegionError("bad_shape") from None
    if pts.shape != (4, 2) or not np.all(np.isfinite(pts)):
        raise ManualRegionError("bad_shape")
    if (pts[:, 0] < 0).any() or (pts[:, 0] > width).any() or (pts[:, 1] < 0).any() or (pts[:, 1] > height).any():
        raise ManualRegionError("outside_image")
    quad = order_quad(pts)
    if not _is_strictly_convex(quad):
        raise ManualRegionError("not_convex")
    sides = [np.linalg.norm(quad[(i + 1) % 4] - quad[i]) for i in range(4)]
    if cv2.contourArea(quad) < MANUAL_MIN_AREA_RATIO * width * height or min(sides) < MANUAL_MIN_SIDE:
        raise ManualRegionError("too_small")
    return quad


def screen_from_region(pixels: np.ndarray, quad: np.ndarray) -> ScreenResult:
    """
    用人工框的四個角（原圖座標，已經過 check_manual_region）組成跟 find_screen 一樣的結果，後面的流程才能共用。

    字高的量法跟 find_screen 挑候選時完全一樣：把框轉正成計分用的小圖，數裡面像一排排字的區塊、取高度中位數，
    再換算回原圖像素。框裡面找不到字（例如框到牆壁）時字高是 0，之後品質檢查會判不能用。
    candidates 是 0：沒有自動產生任何候選。
    排序用 order_quad（跟 check_manual_region 同一套；已經排好的四邊形再排一次結果不變），轉正跟檢查的順序一致。
    """
    quad = order_quad(quad)
    score_image, score_scale = _resize_long_side(pixels, SCORE_LONG_SIDE)
    score_gray = cv2.cvtColor(score_image, cv2.COLOR_BGR2GRAY)
    warped = warp_quad(score_gray, quad * score_scale, SCORE_WARP_WIDTH)
    marks = count_text_marks(warped) if warped is not None else TextMarks()
    char_height = marks.median_height * quad_size(quad)[0] / SCORE_WARP_WIDTH
    return ScreenResult(quad=quad, text_marks=marks.count, char_height=char_height, candidates=0)


def clip_quad(quad: np.ndarray, width: int, height: int) -> list[list[int]]:
    """
    四邊形轉成契約的 screen_region 格式 [[x, y], …]（整數），每個點限制在圖片裡（TODO.md：screen_region 不能超出圖片）。
    """
    return [[int(round(min(max(x, 0), width))), int(round(min(max(y, 0), height)))] for x, y in quad]


def map_box_to_original(box: list[int], inverse: np.ndarray, width: int, height: int) -> list[int]:
    """
    把「轉正後的圖」上的框映回原圖座標（TODO.md：透視校正後，所有框映回原圖座標）。

    做法：框的 4 個角用反矩陣（inverse，轉正矩陣的反矩陣）做透視轉換，回到原圖是一個四邊形，
    取它的外框成矩形 [x0, y0, x1, y1]，再限制在圖片裡。外框會比字稍大一點（斜拍時），但一定框得到那段字。
    """
    x0, y0, x1, y1 = box
    corners = np.array([[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]], dtype=np.float32)
    mapped = cv2.perspectiveTransform(corners, inverse)[0]
    left, top = np.floor(mapped.min(axis=0))
    right, bottom = np.ceil(mapped.max(axis=0))
    clipped = [int(min(max(left, 0), width)), int(min(max(top, 0), height)),
               int(min(max(right, 0), width)), int(min(max(bottom, 0), height))]
    # 映回後若退化成一條線（極端斜拍），至少留 1 像素寬高，讓框保持「左上在右下的左上方」
    if clipped[2] <= clipped[0]:
        clipped[2] = min(clipped[0] + 1, width)
        clipped[0] = clipped[2] - 1
    if clipped[3] <= clipped[1]:
        clipped[3] = min(clipped[1] + 1, height)
        clipped[1] = clipped[3] - 1
    return clipped


def map_quad_to_original(box: list[int], inverse: np.ndarray, width: int, height: int) -> list[list[int]]:
    """
    把「轉正後的圖」上的框，四個角各自映回原圖，回傳斜四邊形 [[x, y] × 4]（左上、右上、右下、左下），點限制在圖片裡。

    跟 map_box_to_original 的差別：那個取外框變成直立長方形（契約的 bbox 格式），斜拍時會被斜度撐大；
    這個保留斜度，覆核頁畫框用（跟標註頁「自動換算的斜四邊形」同一套透視換算），框才貼得住斜拍的字。
    """
    x0, y0, x1, y1 = box
    corners = np.array([[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]], dtype=np.float32)
    mapped = cv2.perspectiveTransform(corners, inverse)[0]
    return [[int(round(min(max(x, 0), width))), int(round(min(max(y, 0), height)))] for x, y in mapped]
