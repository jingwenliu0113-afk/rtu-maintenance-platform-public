"""
M2 改良版第二段：照片品質檢查（docs/02 第 3 節第 2 點、第 5.3 節、第 10 節）。

在整體流程中的位置：

    screen.py 找螢幕 → 【這個檔案：measure 量數字 → precheck 先擋明顯不能用的】 → OCR → 【final_check 再判一次】

為什麼分成 OCR 前、OCR 後兩次：
    - 空白、太糊、過曝、根本沒有螢幕：不用讀字就知道不能用，直接請使用者重拍，省下 OCR 的時間（precheck）。
    - 「是不是設備畫面」「反光有沒有蓋到字」只看影像很難分：例如會議室門牌（有字、背景很亮）會被當成反光。
      所以先讀字，再看有沒有讀到設備畫面才有的關鍵字（ALARM、SAT、RAT、OAD），一起決定（final_check）。

每一項怎麼量（全部是傳統影像處理的統計量，沒有用神經網路；門檻都是看開發組 development 定的，數字寫在常數旁邊）：

    blank 空白（螢幕沒有顯示）
        找不到螢幕，而且整張照片的灰階標準差很小（整張幾乎同一個顏色）。
    blur 模糊
        量「邊緣有多銳利」：清楚的邊緣，亮度在 1～2 個像素內就從暗變亮；糊掉的邊緣要好幾個像素才變過去。
        算法：Sobel 算每個像素的亮度變化（梯度），取最大的那 0.5%（第 99.5 百分位，就是最銳利的那些邊），
        除以亮度範圍——除以亮度範圍是為了讓「暗的照片」和「亮的照片」可以用同一個門檻。
        quality-v3（組長 10/9）：**找得到螢幕時，只量自動找到的螢幕區域**（screen_sharpness）；找不到螢幕時才量整張照片。
          - 為什麼改：validation 的 PHONE-018（可讀）被誤判模糊。前景一大片失焦的牆面把整張照片的銳利度拉低，
            但螢幕本身是清楚的。這個失敗案例是在 validation 上發現的；新規則和門檻只用 development 設計，
            沒有看 PHONE-018 的數字調。舊規則（quality-v2）的結果保留在報告裡，新舊都列。
          - 螢幕區域：轉正後寬度不超過 1000 像素（太大就縮小、不放大，避免放大本身把字變糊）。
          - 亮度範圍用第 0.5 到第 99.5 百分位：螢幕的字只占很少的像素，用第 5 到第 95 百分位時，
            合成畫面那種很平的底色會讓範圍趨近 0、數字爆掉（development 量到 195）。
          - 門檻 SCREEN_BLUR_MIN_SHARPNESS = 0.56：development 可讀手機照片最低 0.623（PHONE-015），
            模糊負例 NEG-001（晃動）0.502，取中間。舊方法量整張照片時 NEG-001 是 0.51、可讀照片最低 0.38，分不開。
        整張照片（找不到螢幕時）：先縮到長邊 1000 像素，亮度範圍用第 5 到第 95 百分位，門檻 0.33（跟 quality-v2 一樣）。
        quality-v5（2026-10-13 誤擋修正，組長 10/13）：螢幕銳利度低於 0.40 才在讀字前擋；0.40～0.56 是「可能模糊」，
        先讀字，設備關鍵字（ALARM、SAT、RAT、OAD，允許差一個字母）讀到 3 種以上才算可讀，並標 blur 提醒人工對照原圖；
        讀不到就照舊判模糊、要求重拍。可能模糊（或平場校正再讀）時，improved.py 另外把信心低於 0.46 的值攔下不輸出（gate-v3）。
          - 為什麼改：development 補拍的正常照片（輕微晃動，字人眼讀得出來）螢幕銳利度 0.464～0.487，
            比晃動負例 NEG-001（0.502）還低：這個量法本身分不開「輕微晃動但讀得出來」和「真的晃糊」，所以改看讀不讀得到字。
            NEG-001 一個關鍵字都讀不到，照樣要求重拍。只用 development（原本 70 張＋補拍 11 張）定，沒看 validation、holdout。
    overexposed 過曝
        螢幕區域（轉正、字高統一成 32 像素後）亮度範圍很小、而且很亮：字和底色都被曝成一片白。
    glare 反光
        螢幕區域裡「很亮（HSV 的 V ≥ 240）又幾乎沒有顏色（S < 60）」的像素連成的最大一塊，占螢幕的比例。
        螢幕本身發的光有顏色（藍底、彩色字），反光是白色的，所以要同時看亮度和飽和度。
        大於 GLARE_REJECT_RATIO 要重拍；介於 GLARE_WARN_RATIO 和它之間，只在 quality_issues 標 glare 並提醒。
    skew 傾斜
        螢幕四邊形的「對邊長度比」：正面拍時左右兩邊一樣長（比值 1），斜拍時近的那邊長、遠的那邊短。
        取上下、左右兩組裡比較小的那個。透視校正可以把斜拍拉回來，所以一般的斜拍只標 skew 並提醒；
        斜到比值小於 SKEW_REJECT_RATIO（幾乎是從側面拍）才要求重拍。
    cropped 裁切
        螢幕四邊形貼到照片邊緣，而且貼邊那一側有字被切到（像字的區塊貼著邊）。
        只看「四邊形貼邊」不夠：近拍時螢幕本來就可能貼邊，但字是完整的（開發組 PHONE-013）。
        quality-v5：貼邊的區塊旁邊（同一行、1.5 個字高以內）要有別的字才算被切到；螢幕外框的邊線離字很遠，不算
        （development 補拍 IMG_7098 被誤判裁切；裁切負例 NEG-003、NEG-013 照樣擋下）。
    too_small 字太小
        screen.py 量到的字高（原圖像素）太小：字只有幾個像素高，放大也讀不出來，請使用者靠近。
    screen_not_found 自動找不到螢幕（組長 10/10）
        空白、模糊、過曝都不成立，但 screen.py 找不到螢幕 → needs_recapture，原因寫 screen_not_found，請使用者重拍
        （之後第 6 步加手動框選螢幕）。找不到螢幕不代表一定不是設備：拍太斜、太遠、螢幕被裁切都可能找不到，
        所以不直接判 unrelated。這時還沒讀字，照片裡的文字本來就不會保留。
    unrelated 非設備畫面（確定非設備才判）
        找到像螢幕的區域，但讀不到任何設備關鍵字，而且裡面像字的區塊也很少（不是「有很多字但讀不出來」）。

限制（誠實說明）：
    - 門檻是用開發組 70 張定的，其中負例只有 15 張；驗證組會另外檢查有沒有擋錯，鎖定測試組不拿來調。
    - 這些統計量看不懂「內容」：例如反光剛好蓋住警報碼但面積很小，可能不會被擋；這種情況靠 OCR 信心門檻和人工覆核。
"""

from dataclasses import dataclass, field

import cv2
import numpy as np

from app.modules.evidence_ocr import screen

# ---- 門檻（看開發組 development 定的；括號裡是開發組量到的數字）----

# 整張照片的灰階標準差小於這個值，而且找不到螢幕 → 空白（空白負例 10.9～12.2；其他找不到螢幕的照片 39～49）
BLANK_MAX_STD = 20.0
# 框（或找）到螢幕，但裡面一個像字的區塊都沒有、而且螢幕區域亮度範圍小於這個值 → 空白（第 6 步人工框選）
# （development 人工框選：空白負例 NEG-004、009、014 都是 35；框裡沒有字但不是空白的 NEG-006 117、NEG-011 122、PHONE-008 125；
#   取中間 76）。自動找螢幕至少要 MIN_TEXT_MARKS 個像字的區塊才算找到，所以這條只有人工框選會走到。
BLANK_SCREEN_MAX_CONTRAST = 76.0
# 上面的條件還要加上「不是模糊」：框裡的螢幕銳利度 ≥ SCREEN_BLUR_MIN_SHARPNESS（空白螢幕只有雜訊，變化相對亮度範圍很陡，
# 開發組 NEG-004、009、014 都是 1.0；嚴重模糊的螢幕內容被抹平，測試用的高斯模糊 61 只有 0.16），
# 或螢幕幾乎完全同一個顏色（亮度範圍小於這個值，量不出銳利度）。組長 10/11 第 4 點：不能把模糊或辨識失敗當成空白
BLANK_FLAT_MAX_CONTRAST = 10.0
# 找不到螢幕時，整張照片的邊緣銳利度小於這個值 → 模糊（失焦負例 0.08、0.30；可讀的手機照片最低 0.38）
BLUR_MIN_SHARPNESS = 0.33
# 找得到螢幕時，螢幕區域的邊緣銳利度小於這個值 → 模糊（quality-v3；development：可讀手機照片最低 0.623、晃動負例 0.502）
SCREEN_BLUR_MIN_SHARPNESS = 0.56
# quality-v5（10/13 誤擋修正）：螢幕銳利度低於這個值才在讀字前直接擋下；介於這個值和 SCREEN_BLUR_MIN_SHARPNESS 之間
# 是「可能模糊」，先讀字，四個設備關鍵字都讀到才算可讀（final_check）。
# development 補拍的正常照片（輕微晃動）0.464～0.487、晃動負例 NEG-001 0.502：銳利度本身分不開，所以改看讀不讀得到字。
# 0.40 低於補拍正常照片最低的 0.464，留一點餘裕；只用 development 定。
SCREEN_BLUR_HARD_MIN_SHARPNESS = 0.40
# 讀字引擎是 PaddleOCR 時（improved.py，RTU_OCR_ENGINE=paddle）直接擋的門檻：PP-OCRv6 small 對模糊比較不怕。
# development＋變化圖 86 組比較 0.40／0.30／0.20／0：0.30 起較模糊變化圖被擋 6 → 2 張、讀錯 0、負例全擋，
# 0.30／0.20／0 結果一樣 → 取最保守的 0.30。只在 Paddle 上測過，Tesseract 照舊用 0.40。
PADDLE_SCREEN_BLUR_HARD_MIN_SHARPNESS = 0.30
# 量螢幕銳利度時，轉正後的寬度上限（只縮小、不放大）
SCREEN_SHARPNESS_MAX_WIDTH = 1000
# 螢幕區域亮度範圍小於這個值、平均亮度又大於 OVEREXPOSED_MIN_MEAN → 過曝（過曝負例範圍 3～4、平均 235；可讀照片範圍最小 26）
OVEREXPOSED_MAX_CONTRAST = 15.0
OVEREXPOSED_MIN_MEAN = 170.0
# 反光：最大一塊白色亮斑占螢幕的比例（反光負例 0.345；可讀照片最大 0.027）
GLARE_REJECT_RATIO = 0.08
GLARE_WARN_RATIO = 0.01
GLARE_MIN_VALUE = 240           # HSV 的 V（亮度）至少這麼亮
GLARE_MAX_SATURATION = 60       # HSV 的 S（飽和度）低於這個值才算「白色」
# 傾斜：對邊長度比（可讀的手機照片最低 0.47）
SKEW_WARN_RATIO = 0.85
SKEW_REJECT_RATIO = 0.30
# 字高（原圖像素）小於這個值 → 太小（可讀的手機照片最小 16.9）
TOO_SMALL_CHAR_HEIGHT = 10.0
# 四邊形的角離照片邊緣多近（照片長邊的比例）算「貼邊」
BORDER_TOUCH_RATIO = 0.005
# 像字的區塊離轉正圖邊緣多近（轉正圖寬或高的比例）算「字被切到」
# （開發組 NEG-003：被切到的字離邊緣 4 像素／寬 480，約 1%；這裡放寬到 2%）
CUT_MARK_RATIO = 0.02
# quality-v5：貼邊的區塊旁邊（同一行、水平距離幾個字高以內）要有別的字，才算「字被切到」（_next_to_text）。
# 字和字的間距不到 1 個字高、單字之間約 1 個字高；1.5 留一點餘裕。只用 development 定。
CUT_MARK_MAX_GAP_CHARS = 1.5
# 讀不到設備關鍵字時，螢幕區域裡像字的區塊少於這個數字 → 非設備畫面；多於 → 有畫面但讀不出來，要重拍
# （非設備照片 9～14 個；模糊的設備畫面 NEG-001 有 29 個）
UNRELATED_MAX_TEXT_MARKS = 20
# 量品質用的影像大小
WHOLE_LONG_SIDE = 1000          # 整張照片縮到長邊 1000 像素再量
NORMALIZED_CHAR_HEIGHT = 32     # 螢幕區域轉正後，字高統一成 32 像素再量（遠拍、近拍才比得起來）

# 版本：門檻或量法改了就改版號，會寫進 model_version
# quality-v4（組長 10/10）：自動找不到螢幕從 unrelated 改成 needs_recapture＋screen_not_found；其他量法、門檻跟 v3 一樣
# quality-v5（10/13 誤擋修正）：螢幕銳利度在 0.40～0.56 之間不直接擋，先讀字，四個設備關鍵字都讀到才算可讀
QUALITY_VERSION = "quality-v5"

# 每一種問題給使用者的重拍建議（docs/02 第 10 節：靠近、對焦、避開反光、完整框入畫面）
ADVICE = {
    "blank": "螢幕看起來沒有顯示內容，請確認設備螢幕已開啟、畫面有顯示再拍。",
    "blur": "照片模糊，請拿穩手機、點一下螢幕對焦後再拍。",
    "overexposed": "畫面過曝（太亮看不到字），請避開強光或降低亮度後再拍。",
    "glare": "螢幕上有反光蓋住畫面，請換個角度避開燈光或窗戶的反光再拍。",
    "skew": "拍攝角度太斜，請盡量正對螢幕再拍。",
    "cropped": "畫面被裁切，請把整個螢幕完整框進照片再拍。",
    "too_small": "螢幕在照片裡太小，請靠近一點，讓螢幕占照片的大部分再拍。",
    "unreadable": "看得到畫面，但讀不到警報碼或讀值，請靠近、對焦、正對螢幕後再拍。",
    "screen_not_found": "系統找不到設備螢幕，請正對螢幕、把整個螢幕完整框進照片，讓螢幕占照片的大部分再拍。",
    "unrelated": "照片裡看不到設備螢幕，請改拍設備的控制面板或顯示畫面。",
}
# 照片可讀，但提醒覆核的人注意的地方
NOTICE = {
    "glare": "畫面有輕微反光，請人工對照原圖確認反光處的文字。",
    "skew": "畫面是斜拍的，已做透視校正，請人工確認警報碼與讀值。",
    "blur": "畫面有點模糊，但設備關鍵字都讀得到，請人工對照原圖確認警報碼與讀值。",
}

QualityStatus = str      # "readable"、"needs_recapture"、"unrelated"（docs/02 第 4.2 節）


@dataclass
class QualityMetrics:
    """量到的數字（每一張都存進結果的 quality_metrics，方便追溯「為什麼被擋」）。"""
    whole_std: float = 0.0
    whole_sharpness: float = 0.0
    screen_found: bool = False
    screen_contrast: float | None = None
    screen_sharpness: float | None = None                       # 螢幕區域的邊緣銳利度（quality-v3）
    screen_mean: float | None = None
    glare_ratio: float | None = None
    side_ratio: float | None = None
    char_height: float = 0.0
    text_marks: int = 0
    touches_border: list[str] = field(default_factory=list)     # 四邊形貼到哪幾邊："left"、"top"、"right"、"bottom"
    cut_text_sides: list[str] = field(default_factory=list)     # 哪幾邊有字被切到

    def as_dict(self) -> dict:
        return {key: (round(value, 4) if isinstance(value, float) else value) for key, value in self.__dict__.items()}


@dataclass
class QualityReport:
    """品質判斷的結果：quality_status、quality_issues（契約第 4.2 節白名單）、給使用者的建議、量到的數字。"""
    status: QualityStatus
    issues: list[str]
    advice: list[str]
    metrics: QualityMetrics


def edge_sharpness(gray: np.ndarray, range_percent: float = 5) -> float:
    """
    邊緣銳利度：梯度第 99.5 百分位 ÷ 亮度範圍（第 range_percent 到第 100 − range_percent 百分位）。算法見檔案開頭 blur。
    整張照片用 5（第 5～95 百分位）；螢幕區域用 0.5（第 0.5～99.5），因為字只占很少的像素。
    """
    values = gray.astype(np.float32)
    low, high = np.percentile(values, [range_percent, 100 - range_percent])
    # Sobel 3×3 的係數總和是 4，除以 4 讓「每個像素亮度變化多少」的單位跟灰階一樣
    grad_x = cv2.Sobel(values, cv2.CV_32F, 1, 0, ksize=3) / 4
    grad_y = cv2.Sobel(values, cv2.CV_32F, 0, 1, ksize=3) / 4
    magnitude = np.hypot(grad_x, grad_y)
    return float(np.percentile(magnitude, 99.5) / max(high - low, 1.0))


def _side_ratio(quad: np.ndarray) -> float:
    """對邊長度比，取上下、左右兩組裡比較小的（1 = 正面拍，越小越斜）。"""
    tl, tr, br, bl = quad
    left, right = np.linalg.norm(bl - tl), np.linalg.norm(br - tr)
    top, bottom = np.linalg.norm(tr - tl), np.linalg.norm(br - bl)
    return float(min(min(left, right) / max(left, right, 1e-6), min(top, bottom) / max(top, bottom, 1e-6)))


def _touching_sides(quad: np.ndarray, width: int, height: int) -> list[str]:
    """四邊形貼到照片的哪幾邊。"""
    margin = BORDER_TOUCH_RATIO * max(width, height)
    sides = []
    if quad[:, 0].min() <= margin:
        sides.append("left")
    if quad[:, 1].min() <= margin:
        sides.append("top")
    if quad[:, 0].max() >= width - margin:
        sides.append("right")
    if quad[:, 1].max() >= height - margin:
        sides.append("bottom")
    return sides


def _cut_text_sides(gray: np.ndarray, quad: np.ndarray, sides: list[str]) -> list[str]:
    """
    貼邊的那幾側，有沒有像字的區塊貼著邊（＝字被照片邊緣切到）。

    做法：把螢幕四邊形轉正成 screen.py 計分用的大小，用同一個 count_text_marks 找出像字的區塊，
    看有沒有區塊離「貼邊那一側」不到 CUT_MARK_RATIO（寬或高的 2%）。四邊形貼邊時，轉正圖的那一側就是照片的邊緣。
    """
    if not sides:
        return []
    warped = screen.warp_quad(gray, quad, screen.SCORE_WARP_WIDTH)
    if warped is None:
        return []
    height, width = warped.shape
    near_x, near_y = CUT_MARK_RATIO * width, CUT_MARK_RATIO * height
    marks = screen.count_text_marks(warped)
    cut = []
    for side in sides:
        for box in marks.boxes:
            x, y, w, h = box
            if (((side == "left" and x <= near_x) or (side == "top" and y <= near_y)
                    or (side == "right" and x + w >= width - near_x)
                    or (side == "bottom" and y + h >= height - near_y))
                    and _next_to_text(box, marks.boxes, marks.median_height)):
                cut.append(side)
                break
    return cut


def _next_to_text(box: tuple[int, int, int, int], boxes: list[tuple[int, int, int, int]], char_height: float) -> bool:
    """
    quality-v5：這個區塊旁邊有沒有同一行的字（水平距離不超過 CUT_MARK_MAX_GAP_CHARS 個字高）。
    被照片邊緣切到的字是一行字的一部分，旁邊一定有字；螢幕外框的邊線、支架離字很遠
    （development 補拍 IMG_7098：轉正圖最右邊一條寬 6 像素的外框邊線，離最近的字超過 4 個字高，被誤判裁切）。
    """
    x, y, w, h = box
    center = y + h / 2
    for other in boxes:
        if other == box:
            continue
        ox, oy, ow, oh = other
        same_row = abs((oy + oh / 2) - center) <= char_height / 2
        gap = max(ox - (x + w), x - (ox + ow), 0)
        if same_row and gap <= CUT_MARK_MAX_GAP_CHARS * char_height:
            return True
    return False


def measure(pixels: np.ndarray, found: screen.ScreenResult) -> QualityMetrics:
    """
    量所有品質數字（不做判斷）。found 是 screen.find_screen 的結果。

    一律在 screen-v1 找到的區域（found.seed）上量：這個檔案的門檻（模糊、反光、過曝、傾斜、字太小）都是用 screen-v1 的區域
    在開發組定的。screen-v2 的四邊形比較準，但同一張照片換了區域，量到的數字會不一樣（開發組 PHONE-006 的螢幕銳利度
    0.851 → 0.507，因為新四邊形包到黑色外殼；NEG-008 的反光比例 0.345 → 0.031，因為舊四邊形其實框到整張照片），
    不能直接沿用舊門檻。所以 screen-v2 只改轉正和讀字用的四邊形，品質判斷跟以前完全一樣；
    品質改用新區域、重新定門檻，要等開發組有更多樣本（尤其是「找得到螢幕的模糊照片」）。
    """
    found = found.seed if found.seed is not None else found
    height, width = pixels.shape[:2]
    gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    scale = min(1.0, WHOLE_LONG_SIDE / max(height, width))
    whole = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    metrics = QualityMetrics(whole_std=float(whole.std()), whole_sharpness=edge_sharpness(whole),
                             char_height=found.char_height, text_marks=found.text_marks)
    if found.quad is None:
        return metrics

    quad = found.quad
    metrics.screen_found = True
    metrics.side_ratio = _side_ratio(quad)
    metrics.touches_border = _touching_sides(quad, width, height)
    metrics.cut_text_sides = _cut_text_sides(gray, quad, metrics.touches_border)

    # 螢幕區域轉正，字高統一成 NORMALIZED_CHAR_HEIGHT（遠拍的小螢幕放大、近拍的大螢幕縮小），再量亮度與反光
    quad_width, quad_height = screen.quad_size(quad)
    norm_width = int(np.clip(quad_width * NORMALIZED_CHAR_HEIGHT / max(found.char_height, 1.0), 100, 3000))
    norm_height = max(int(round(norm_width * quad_height / quad_width)), 1)
    matrix = screen.perspective_matrix(quad, norm_width, norm_height)
    color = cv2.warpPerspective(pixels, matrix, (norm_width, norm_height))
    screen_gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
    low, high = np.percentile(screen_gray, [5, 95])
    metrics.screen_contrast = float(high - low)
    metrics.screen_mean = float(screen_gray.mean())

    # 螢幕區域的銳利度（quality-v3）：原尺寸轉正，寬度超過 1000 才縮小（不放大）
    sharp_width = int(min(quad_width, SCREEN_SHARPNESS_MAX_WIDTH))
    sharp_height = max(int(round(sharp_width * quad_height / quad_width)), 1)
    screen_only = cv2.warpPerspective(gray, screen.perspective_matrix(quad, sharp_width, sharp_height),
                                      (sharp_width, sharp_height), flags=cv2.INTER_LINEAR)
    metrics.screen_sharpness = edge_sharpness(screen_only, range_percent=0.5)

    hsv = cv2.cvtColor(color, cv2.COLOR_BGR2HSV)
    glare = ((hsv[..., 2] >= GLARE_MIN_VALUE) & (hsv[..., 1] < GLARE_MAX_SATURATION)).astype(np.uint8)
    count, _, stats, _ = cv2.connectedComponentsWithStats(glare, connectivity=8)
    largest = int(stats[1:, cv2.CC_STAT_AREA].max()) if count > 1 else 0
    metrics.glare_ratio = largest / float(norm_width * norm_height)
    return metrics


def _report(status: QualityStatus, issues: list[str], metrics: QualityMetrics, advice_keys: list[str]) -> QualityReport:
    return QualityReport(status=status, issues=issues, advice=[ADVICE[key] for key in advice_keys], metrics=metrics)


def precheck(metrics: QualityMetrics, hard_floor: float = SCREEN_BLUR_HARD_MIN_SHARPNESS) -> QualityReport | None:
    """
    OCR 之前就能判斷「不能用」的照片：空白、模糊、過曝、找不到螢幕。可以繼續 OCR 時回 None。
    判斷順序：空白 → 模糊 → 過曝 → 找不到螢幕（前面的成立就不再往下看，給使用者一個最主要的原因）。
    """
    if not metrics.screen_found and metrics.whole_std < BLANK_MAX_STD:
        return _report("needs_recapture", ["blank"], metrics, ["blank"])
    # 第 6 步人工框選：框了螢幕就不會走到上面那一行，所以另外依「螢幕影像本身」判斷空白（不是看 OCR 有沒有讀到字）：
    #   影像裡沒有像字的形狀（text_marks，OpenCV 找的連通區塊）、亮度範圍很小，而且不是模糊（或幾乎完全同一個顏色）。
    # 要放在模糊前面：整片同一個顏色的螢幕量不到邊緣，銳利度是 0，會被誤判成模糊。
    # 自動找到的螢幕一定有字（至少 MIN_TEXT_MARKS 個像字的區塊），不受影響，所以 quality 版號不變（仍是 v4）
    if (metrics.screen_found and metrics.text_marks == 0
            and metrics.screen_contrast is not None and metrics.screen_contrast < BLANK_SCREEN_MAX_CONTRAST
            and (metrics.screen_contrast < BLANK_FLAT_MAX_CONTRAST
                 or (metrics.screen_sharpness or 0.0) >= SCREEN_BLUR_MIN_SHARPNESS)):
        return _report("needs_recapture", ["blank"], metrics, ["blank"])
    # quality-v3：找得到螢幕就只看螢幕區域，找不到才看整張照片（見檔案開頭 blur）
    # quality-v5：找得到螢幕時，只有很模糊（< SCREEN_BLUR_HARD_MIN_SHARPNESS）才在讀字前擋；可能模糊的交給 final_check
    blurred = (metrics.screen_sharpness < hard_floor if metrics.screen_found
               else metrics.whole_sharpness < BLUR_MIN_SHARPNESS)
    if blurred:
        return _report("needs_recapture", ["blur"], metrics, ["blur"])
    if (metrics.screen_found and metrics.screen_contrast < OVEREXPOSED_MAX_CONTRAST
            and metrics.screen_mean > OVEREXPOSED_MIN_MEAN):
        return _report("needs_recapture", ["overexposed"], metrics, ["overexposed"])
    if not metrics.screen_found:
        # 組長 10/10：自動找不到螢幕改成請使用者重拍並保留原因；確定非設備（final_check）才判 unrelated
        return _report("needs_recapture", ["screen_not_found"], metrics, ["screen_not_found"])
    return None


# quality-v5：可能模糊的照片，至少要讀到幾種設備關鍵字（ALARM、SAT、RAT、OAD，允許差一個字母）才算可讀。
# development：補拍的正常照片（輕微晃動）3～4 種；晃動負例 NEG-001 一個都讀不到。只用 development 定。
MAYBE_BLURRED_MIN_ANCHORS = 3


def maybe_blurred(metrics: QualityMetrics, hard_floor: float = SCREEN_BLUR_HARD_MIN_SHARPNESS) -> bool:
    """quality-v5：找得到螢幕，銳利度介於 SCREEN_BLUR_HARD_MIN_SHARPNESS 和 SCREEN_BLUR_MIN_SHARPNESS 之間（可能模糊）。"""
    return (metrics.screen_found and metrics.screen_sharpness is not None
            and hard_floor <= metrics.screen_sharpness < SCREEN_BLUR_MIN_SHARPNESS)


def final_check(metrics: QualityMetrics, anchor_words: int, near_anchor_words: int | None = None,
                hard_floor: float = SCREEN_BLUR_HARD_MIN_SHARPNESS) -> QualityReport:
    """
    OCR 之後的判斷。anchor_words：OCR 讀到幾個設備關鍵字（ALARM、SAT、RAT、OAD，improved.py 算）。
    near_anchor_words：允許差一個字母時讀到幾種（improved.count_near_anchor_words）；不給就跟 anchor_words 一樣。

    0. quality-v5：螢幕銳利度落在「可能模糊」的範圍（maybe_blurred），near_anchor_words 少於 MAYBE_BLURRED_MIN_ANCHORS
       → needs_recapture（blur）；讀得到 → 照下面判斷，可讀時標 blur 並提醒人工對照原圖。
    1. 一個關鍵字都沒讀到：像字的區塊很少 → unrelated（不管有沒有反光）；很多 → 有畫面但讀不出來，needs_recapture。
    2. 讀得到關鍵字，但反光太大、字被切到、字太小、斜到幾乎從側面拍 → needs_recapture（可能有好幾個問題，全部列出）。
    3. 其他 → readable；輕微反光、一般斜拍只標在 quality_issues 並提醒人工確認（契約第 5.2 節範例：readable 也可以有 skew）。
    """
    glare = metrics.glare_ratio or 0.0
    side_ratio = metrics.side_ratio if metrics.side_ratio is not None else 1.0
    rejecting = []
    if glare >= GLARE_REJECT_RATIO:
        rejecting.append("glare")
    if side_ratio < SKEW_REJECT_RATIO:
        rejecting.append("skew")
    if metrics.cut_text_sides:
        rejecting.append("cropped")
    if metrics.char_height < TOO_SMALL_CHAR_HEIGHT:
        rejecting.append("too_small")

    near_anchor_words = anchor_words if near_anchor_words is None else near_anchor_words
    if maybe_blurred(metrics, hard_floor) and near_anchor_words < MAYBE_BLURRED_MIN_ANCHORS:
        # quality-v5：可能模糊的照片，設備關鍵字讀不到 MAYBE_BLURRED_MIN_ANCHORS 種 → 當成模糊，請使用者重拍（也列出其他問題）
        return _report("needs_recapture", ["blur", *rejecting], metrics, ["blur", *rejecting])
    if maybe_blurred(metrics, hard_floor):
        anchor_words = max(anchor_words, near_anchor_words)    # 可能模糊時，差一個字母的關鍵字也算讀到
    if anchor_words == 0:
        # 讀不到關鍵字、像字的區塊又少：當成非設備畫面（例如門牌、海報），不再細分反光或裁切
        if metrics.text_marks < UNRELATED_MAX_TEXT_MARKS:
            return _report("unrelated", [], metrics, ["unrelated"])
        return _report("needs_recapture", rejecting, metrics, rejecting or ["unreadable"])
    if rejecting:
        return _report("needs_recapture", rejecting, metrics, rejecting)

    warn = []
    if maybe_blurred(metrics, hard_floor):
        warn.append("blur")
    if glare >= GLARE_WARN_RATIO:
        warn.append("glare")
    if side_ratio < SKEW_WARN_RATIO:
        warn.append("skew")
    return QualityReport(status="readable", issues=warn, advice=[NOTICE[key] for key in warn], metrics=metrics)
