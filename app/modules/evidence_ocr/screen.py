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

# 找螢幕方法的版本：方法或參數改了就改版號，會寫進 model_version
SCREEN_VERSION = "screen-v1"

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


@dataclass
class TextMarks:
    """一個區域裡「像一排排字」的區塊統計（count_text_marks 的結果）。"""
    count: int = 0                      # 像字、而且排成一排的區塊數
    median_height: float = 0.0          # 這些區塊的高度中位數（在被數的那張圖上，像素）
    boxes: list[tuple[int, int, int, int]] = field(default_factory=list)    # 每個區塊的 (x, y, 寬, 高)


@dataclass
class ScreenResult:
    """
    找螢幕的結果。

    quad              螢幕四個角（原圖座標，左上、右上、右下、左下），找不到時是 None
    text_marks        螢幕裡像字的區塊數（找不到時是全圖最好的那個候選的分數，給品質檢查參考）
    char_height       螢幕裡字的高度，換算成「原圖像素」；之後用來決定要放大多少倍、判斷字是不是太小
    candidates        總共評估了幾個候選四邊形（除錯、報告用）
    """
    quad: np.ndarray | None
    text_marks: int
    char_height: float
    candidates: int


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
                             boxes=[tuple(int(v) for v in stats[i, :4]) for i in in_row])
    return best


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


def find_screen(pixels: np.ndarray) -> ScreenResult:
    """
    在照片裡找設備螢幕，回傳四個角（原圖座標）。方法見檔案開頭。

    參數 pixels：OpenCV 的 BGR 陣列（已依 EXIF 轉正，image_files.decode_image 的結果）。
    """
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


# ---------------------------------------------------------------------------
# 人工框選螢幕（docs/02 第 7.2 節第 1 點「螢幕區域定位／人工框選備援」、第 10 節；組長 10/10）
# 自動找不到螢幕（或找錯）時，使用者在覆核頁點出螢幕四個角，辨識改用這個範圍。
# ---------------------------------------------------------------------------

# 框太小就不可能是讀得出字的螢幕：面積至少占照片 1%，而且每一邊至少 20 像素
MANUAL_MIN_AREA_RATIO = 0.01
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


def check_manual_region(points: Any, width: int, height: int) -> np.ndarray:
    """
    檢查使用者框的四個角，回傳排好順序（左上、右上、右下、左下）的四邊形。不合格丟 ManualRegionError。

    檢查順序：
      1. 剛好 4 個 [x, y]，都是正常的數字
      2. 每個點都在照片裡（0 ≤ x ≤ 寬、0 ≤ y ≤ 高；剛好在邊上可以，近拍時螢幕會貼到照片邊緣）
      3. 照順序重排（order_corners）：使用者從哪個角開始、照什麼順序點都可以。
         重排後四個點要都不一樣、而且是凸四邊形（cv2.isContourConvex）；
         有點重疊、三點在一直線上、凹四邊形，重排時會挑到同一個點兩次，或不是凸的 → 擋下
      4. 面積至少占照片 MANUAL_MIN_AREA_RATIO、每一邊至少 MANUAL_MIN_SIDE 像素
    """
    pts = np.asarray(points, dtype=np.float64)
    if pts.shape != (4, 2) or not np.all(np.isfinite(pts)):
        raise ManualRegionError("bad_shape")
    if (pts[:, 0] < 0).any() or (pts[:, 0] > width).any() or (pts[:, 1] < 0).any() or (pts[:, 1] > height).any():
        raise ManualRegionError("outside_image")
    quad = order_corners(pts)
    if len({(float(x), float(y)) for x, y in quad}) < 4 or not cv2.isContourConvex(quad):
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
    """
    quad = order_corners(quad)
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
