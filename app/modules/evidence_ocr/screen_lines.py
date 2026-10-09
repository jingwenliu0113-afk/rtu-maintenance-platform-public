"""
M2 找螢幕第二版（screen-v2）的第一部分：用「直線」組成候選四邊形。screen.py 的 find_screen 會呼叫這裡。

為什麼需要（2026-10-09 開發組失敗照片診斷，見工作紀錄「失敗照片診斷圖」）：
    screen-v1 的候選四邊形來自「把螢幕切成完整的一塊區域，再把外形近似成四邊形」。
    螢幕上有斜的反光（PHONE-008）、螢幕跟深色支架連在一起（PHONE-012）、或亮度從一邊漸漸變化時，
    切不出完整的一塊，近似出來的四邊形就會有一條邊斜切過螢幕或跑到螢幕外面。
    開發組 15 張手機照片中，有 7 張的候選裡「根本沒有」方向正確的四邊形；轉正後整個畫面變成斜體，
    後面的 Tesseract 找不到欄位、點陣切字也跟著錯（失敗的 10 張中有 8 張是這個原因）。
    區塊不完整時，螢幕的「邊框」仍然是一條清楚的直線，所以改用直線來組四邊形。

方法（全部是傳統影像處理；OpenCV 提供線段偵測，其餘的組合與計算在這裡寫）：

    1. 找線段（detect_segments）
       LSD（Line Segment Detector，von Gioi 等人 2010）：依照每個像素的亮度梯度方向，把方向一致、連在一起的像素
       長成一個長方形區域，再用統計檢定（a contrario）判斷是不是真的線段。不需要調門檻，雜訊產生的假線段很少。
       只留長度至少是搜尋範圍長邊 MIN_SEGMENT_RATIO 的線段（太短的多半是字的筆畫）。

    2. 把線段合併成直線（merge_segments）
       同一條螢幕邊框常被反光、文字擋住而斷成好幾段。由長到短處理每條線段：
       方向跟某條已有直線相差不到 MERGE_MAX_ANGLE 度、兩個端點離那條直線都不到 MERGE_MAX_DISTANCE 像素，就併進去，
       否則開一條新的直線。每次併入後重新擬合：
         加權主成分分析——所有端點以「所屬線段的長度」為權重，算加權共變異矩陣，最大特徵值的特徵向量就是直線方向
         （等於「垂直距離平方和最小」的直線，長的線段影響比較大）。

    3. 邊的支撐度（Line.coverage）
       候選四邊形的每條邊，應該真的有線段沿著它（螢幕的邊框）。支撐度＝這條邊被線段蓋住的長度比例。
       每條直線事先算好「累積覆蓋函數」C(t)：沿著直線方向走到位置 t 時，累積有多長被線段蓋住
       （先把線段投影到直線上、合併重疊的區間，C(t) 就是一條分段線性的遞增函數）。
       任何一段 [t0, t1] 的覆蓋長度＝C(t1) − C(t0)，用 np.interp 一次算完所有候選——
       概念跟影像處理的「積分圖」一樣：先累加一次，之後任何區間都只要兩次查表。

    4. 四條直線組成四邊形（quads_from_lines）
       任選 2 條接近水平、2 條接近垂直的直線，用齊次座標求交點：
       直線 ax + by + c = 0 寫成 (a, b, c)，兩條直線的交點＝兩個向量的外積（cross product），再除以第三個分量。
       所有組合一次用陣列計算，篩掉：交點跑到範圍外太遠、不是凸四邊形、面積太小、任何一條邊的支撐度不夠。

    5. 在起點附近找（find_line_quads）
       用 screen-v1 找到的四邊形當「起點」：它不一定準，但開發組每張都跟螢幕有重疊。
       只在起點外框往外擴 ROI_MARGIN 倍的範圍裡找直線，而且把範圍縮放到長邊 ROI_LONG_SIDE 像素，
       這樣「線段夠長」的標準會跟著螢幕大小調整：遠拍的小螢幕，邊框才不會被房間裡更長的窗簾線擠掉。
       挑直線時分兩組：整個範圍裡支撐度最高的 TOP_LINES 條，加上中點落在起點附近、支撐度最高的 NEAR_LINES 條
       （開發組 PHONE-015：螢幕右邊框旁邊有一大片窗簾直線，只挑最長的會漏掉邊框）。
       範圍的邊剛好是照片的邊時，照片的邊也當成一條完整的直線（PHONE-004：螢幕右邊超出照片）。

    這裡只負責「產生候選」；哪一個才是螢幕，由 screen.py 用「轉正後文字是否端正」來挑。

參數都是看開發組（development）的 15 張手機照片定的：
    開發組裡「候選中有方向正確（邊的方向差 ≤ 3 度、跟標註重疊 > 0.75）的四邊形」的照片，
    screen-v1 是 6/15；用這個檔案的方法是 14/15（剩下 PHONE-013 最好的候選差 5.7 度，因為它框到外殼、標註框的是顯示區）。
    驗證組（validation）和鎖定測試組（holdout）沒有拿來調。
"""

import itertools
from dataclasses import dataclass, field

import cv2
import numpy as np

# ---- 參數（看開發組定的；改了要重跑評估）----

# 線段至少要是搜尋範圍長邊的 4%（範圍 800 像素時是 32 像素）；更短的多半是字的筆畫或雜紋
MIN_SEGMENT_RATIO = 0.04
# 合併線段：方向相差不到 3 度、端點離直線不到 3 像素，算同一條直線
MERGE_MAX_ANGLE = 3.0
MERGE_MAX_DISTANCE = 3.0
# 跟水平（或垂直）方向相差不到 40 度，才算「接近水平（垂直）」的直線（手機拍照不會把螢幕轉超過這個角度）
MAX_TILT_FROM_AXIS = 40.0
# 每條邊至少一半的長度要有線段沿著它
MIN_EDGE_SUPPORT = 0.5
# 搜尋範圍：起點外框往外擴 1.25 倍（起點只框到螢幕一部分時也包得到整個螢幕；PHONE-004 起點只有螢幕寬的 45%）
ROI_MARGIN = 1.25
# 搜尋範圍縮放到長邊 800 像素再找線段（只縮小、不放大）
ROI_LONG_SIDE = 800
# 挑直線：全部裡面支撐度最高的 20 條，加上起點附近（外框往外 25% 以內）最高的 12 條
TOP_LINES = 20
NEAR_LINES = 12
NEAR_MARGIN = 0.25
# 候選面積至少是起點的 25%（比起點小很多的四邊形，通常只框到一行字）
MIN_AREA_OF_SEED = 0.25
# 交點可以超出搜尋範圍一點點（5%），容許螢幕的角剛好在範圍邊上
CORNER_OUTSIDE_RATIO = 0.05
# 最多交給 screen.py 計分的候選數（依邊的支撐度排序，取前面的）。直線組合可能上千個（開發組 PHONE-014 有 959 個），
# 全部計分要 8 秒。開發組模擬：只留前 60 個以上，挑到的結果跟全部計分一樣；前 40 個以下會漏掉 PHONE-007。
# 開發組實測（點陣版）：100 個時 p95 3.0 秒、60 個時 1.9 秒，準確度差不多（警報碼 39 vs 40/41、讀值 159 vs 157/165）
MAX_CANDIDATES = 60


@dataclass
class Line:
    """
    一條直線，由好幾條共線的線段合併而成。

    point      直線上的一點（所有端點的加權中心）
    direction  直線方向的單位向量
    segments   組成這條直線的線段，每一列是 (x1, y1, x2, y2)
    """
    point: np.ndarray
    direction: np.ndarray
    segments: np.ndarray
    _breaks: np.ndarray = field(default=None, repr=False)          # 累積覆蓋函數的斷點 t
    _covered: np.ndarray = field(default=None, repr=False)         # 每個斷點的累積覆蓋長度

    @property
    def support(self) -> float:
        """支撐度：所有線段的長度總和。"""
        return float(np.hypot(self.segments[:, 2] - self.segments[:, 0], self.segments[:, 3] - self.segments[:, 1]).sum())

    @property
    def angle(self) -> float:
        """方向角（度，0～180）。0 是水平、90 是垂直（影像座標的 y 往下）。"""
        return float(np.degrees(np.arctan2(self.direction[1], self.direction[0])) % 180)

    @property
    def homogeneous(self) -> np.ndarray:
        """齊次座標 (a, b, c)：直線 ax + by + c = 0。法向量 (a, b) 跟方向垂直。"""
        normal = np.array([-self.direction[1], self.direction[0]])
        return np.array([normal[0], normal[1], -normal @ self.point])

    def position(self, points: np.ndarray) -> np.ndarray:
        """點投影到直線上的位置 t（沿著 direction 量，從 point 起算）。points 是 N×2。"""
        return (np.asarray(points, np.float64) - self.point) @ self.direction

    def coverage(self, starts: np.ndarray, ends: np.ndarray) -> np.ndarray:
        """
        從 starts[i] 到 ends[i] 這段邊，被線段蓋住的長度比例（N 段一次算）。
        用累積覆蓋函數 C(t)：覆蓋長度＝C(t1) − C(t0)（見檔案開頭第 3 點）。
        """
        if self._breaks is None:
            self._build_coverage()
        t0, t1 = self.position(starts), self.position(ends)
        low, high = np.minimum(t0, t1), np.maximum(t0, t1)
        covered = np.interp(high, self._breaks, self._covered) - np.interp(low, self._breaks, self._covered)
        return covered / np.maximum(high - low, 1e-6)

    def _build_coverage(self) -> None:
        """把線段投影到直線上，合併重疊的區間，做成分段線性的累積覆蓋函數。"""
        intervals = sorted(tuple(sorted(self.position(segment.reshape(2, 2)))) for segment in self.segments)
        merged: list[list[float]] = []
        for low, high in intervals:
            if merged and low <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], high)
            else:
                merged.append([low, high])
        breaks, covered, total = [-1e12], [0.0], 0.0         # 左右各加一個很遠的點，範圍外的 t 查得到 0 或總長
        for low, high in merged:
            breaks += [low, high]
            covered += [total, total + high - low]
            total += high - low
        self._breaks = np.array(breaks + [1e12])
        self._covered = np.array(covered + [total])


@dataclass
class LineQuad:
    """四條直線組成的候選四邊形。quad 是左上、右上、右下、左下；support 是四條邊裡最低的支撐度。"""
    quad: np.ndarray
    support: float


def detect_segments(gray: np.ndarray, min_length: float) -> np.ndarray:
    """LSD 找線段，只留長度至少 min_length 像素的。回傳 N×4：(x1, y1, x2, y2)。"""
    found = cv2.createLineSegmentDetector().detect(gray)[0]
    if found is None:
        return np.zeros((0, 4), np.float32)
    segments = found.reshape(-1, 4)
    lengths = np.hypot(segments[:, 2] - segments[:, 0], segments[:, 3] - segments[:, 1])
    return segments[lengths >= min_length]


def _fit_line(segments: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """加權主成分分析擬合直線：端點以所屬線段的長度為權重（見檔案開頭第 2 點）。回傳 (中心點, 方向)。"""
    points = segments.reshape(-1, 2).astype(np.float64)
    lengths = np.hypot(segments[:, 2] - segments[:, 0], segments[:, 3] - segments[:, 1])
    weights = np.repeat(lengths, 2)
    center = (points * weights[:, None]).sum(axis=0) / weights.sum()
    centered = points - center
    covariance = (centered * weights[:, None]).T @ centered
    _, eigenvectors = np.linalg.eigh(covariance)               # 特徵值由小到大，最後一個是最大的
    return center, eigenvectors[:, -1]


def merge_segments(segments: np.ndarray, max_angle: float = MERGE_MAX_ANGLE,
                   max_distance: float = MERGE_MAX_DISTANCE) -> list[Line]:
    """把共線的線段合併成直線（見檔案開頭第 2 點）。"""
    segments = np.asarray(segments, np.float64).reshape(-1, 4)
    lengths = np.hypot(segments[:, 2] - segments[:, 0], segments[:, 3] - segments[:, 1])
    groups: list[list[int]] = []
    lines: list[Line] = []
    for index in np.argsort(-lengths):                         # 由長到短：長的線段先決定直線的位置
        segment = segments[index]
        direction = segment[2:] - segment[:2]
        angle = np.degrees(np.arctan2(direction[1], direction[0])) % 180
        for group, line in zip(groups, lines):
            gap = abs(angle - line.angle)
            if min(gap, 180 - gap) > max_angle:
                continue
            normal = np.array([-line.direction[1], line.direction[0]])
            if np.abs((segment.reshape(2, 2) - line.point) @ normal).max() > max_distance:
                continue
            group.append(index)
            center, line_direction = _fit_line(segments[group])
            line.point, line.direction, line.segments = center, line_direction, segments[group]
            line._breaks = None                                # 線段變了，累積覆蓋函數要重算
            break
        else:
            groups.append([index])
            center, line_direction = _fit_line(segments[[index]])
            lines.append(Line(point=center, direction=line_direction, segments=segments[[index]]))
    return lines


def border_line(start: tuple[float, float], end: tuple[float, float]) -> Line:
    """照片的邊緣當成一條「完全被蓋住」的直線（螢幕超出照片時，照片邊緣就是看得到的那一段螢幕的邊）。"""
    segment = np.array([[*start, *end]], np.float64)
    direction = segment[0, 2:] - segment[0, :2]
    return Line(point=segment[0, :2].copy(), direction=direction / np.linalg.norm(direction), segments=segment)


def _intersections(first: np.ndarray, second: np.ndarray) -> np.ndarray:
    """
    兩組直線（齊次座標，P×3 和 Q×3）兩兩求交點，回傳 P×Q×2。
    交點＝兩個齊次向量的外積，再除以第三個分量；平行線的第三個分量是 0，交點變成無限遠（inf 或 nan），之後會被篩掉。
    """
    crossed = np.cross(first[:, None, :], second[None, :, :])
    with np.errstate(divide="ignore", invalid="ignore"):
        return crossed[..., :2] / crossed[..., 2:3]


def quads_from_lines(horizontal: list[Line], vertical: list[Line], image_size: tuple[int, int],
                     min_area: float, min_support: float = MIN_EDGE_SUPPORT) -> list[LineQuad]:
    """
    任選 2 條水平、2 條垂直直線組成四邊形（見檔案開頭第 4 點）。image_size 是 (寬, 高)，用來篩掉角跑太遠的組合。
    """
    horizontal_pairs = list(itertools.combinations(range(len(horizontal)), 2))
    vertical_pairs = list(itertools.combinations(range(len(vertical)), 2))
    if not horizontal_pairs or not vertical_pairs:
        return []
    width, height = image_size
    h_lines = np.array([line.homogeneous for line in horizontal])
    v_lines = np.array([line.homogeneous for line in vertical])
    first_h = h_lines[[a for a, _ in horizontal_pairs]]
    second_h = h_lines[[b for _, b in horizontal_pairs]]
    first_v = v_lines[[a for a, _ in vertical_pairs]]
    second_v = v_lines[[b for _, b in vertical_pairs]]
    # 四個交點：(第一條水平, 第一條垂直)、(第一條水平, 第二條垂直)、(第二條水平, 第二條垂直)、(第二條水平, 第一條垂直)
    corners = np.stack([_intersections(first_h, first_v), _intersections(first_h, second_v),
                        _intersections(second_h, second_v), _intersections(second_h, first_v)], axis=2)
    corners = corners.reshape(-1, 4, 2)                         # 每個組合一列：P×Q 個四邊形
    h_index = np.repeat(np.arange(len(horizontal_pairs)), len(vertical_pairs))
    v_index = np.tile(np.arange(len(vertical_pairs)), len(horizontal_pairs))

    # 篩選一：角都是有限的、沒有跑出範圍太遠
    margin_x, margin_y = CORNER_OUTSIDE_RATIO * width, CORNER_OUTSIDE_RATIO * height
    xs, ys = corners[..., 0], corners[..., 1]
    with np.errstate(invalid="ignore"):
        keep = (np.isfinite(corners).all(axis=(1, 2))
                & (xs > -margin_x).all(axis=1) & (xs < width + margin_x).all(axis=1)
                & (ys > -margin_y).all(axis=1) & (ys < height + margin_y).all(axis=1))
    # 篩選二：凸四邊形（沿著四個角走，每次轉彎的方向都一樣：相鄰兩條邊的外積同號）、面積夠大（鞋帶公式）
    edges = np.roll(corners, -1, axis=1) - corners
    turns = edges[..., 0] * np.roll(edges, -1, axis=1)[..., 1] - edges[..., 1] * np.roll(edges, -1, axis=1)[..., 0]
    area = 0.5 * np.abs((xs * np.roll(ys, -1, axis=1) - np.roll(xs, -1, axis=1) * ys).sum(axis=1))
    with np.errstate(invalid="ignore"):
        keep &= ((turns > 0).all(axis=1) | (turns < 0).all(axis=1)) & (area >= min_area)
    kept = np.flatnonzero(keep)
    if kept.size == 0:
        return []

    # 篩選三：四條邊的支撐度（取最低的）。同一條直線上的邊一起算，np.interp 一次處理
    corners, h_index, v_index = corners[kept], h_index[kept], v_index[kept]
    h_pairs, v_pairs = np.array(horizontal_pairs)[h_index], np.array(vertical_pairs)[v_index]
    edge_specs = [(horizontal, h_pairs[:, 0], 0, 1), (vertical, v_pairs[:, 1], 1, 2),
                  (horizontal, h_pairs[:, 1], 3, 2), (vertical, v_pairs[:, 0], 0, 3)]
    support = np.full(len(kept), np.inf)
    for lines, line_index, start, end in edge_specs:
        cover = np.empty(len(kept))
        for which in np.unique(line_index):
            chosen = line_index == which
            cover[chosen] = lines[which].coverage(corners[chosen, start], corners[chosen, end])
        support = np.minimum(support, cover)

    results = []
    for quad, edge_support in zip(corners, support):
        if edge_support >= min_support:
            results.append(LineQuad(quad=_order_by_lines(quad), support=float(edge_support)))
    return results


def _order_by_lines(quad: np.ndarray) -> np.ndarray:
    """
    把四個交點排成左上、右上、右下、左下。
    兩條水平線哪條在上面、兩條垂直線哪條在左邊，組合時不知道，所以用交點的位置排：
    上面兩個角是 y 比較小的那兩個，各自再用 x 分左右。
    """
    by_y = quad[np.argsort(quad[:, 1])]
    top = by_y[:2][np.argsort(by_y[:2, 0])]
    bottom = by_y[2:][np.argsort(by_y[2:, 0])]
    return np.array([top[0], top[1], bottom[1], bottom[0]], dtype=np.float32)


def _pick_lines(lines: list[Line], horizontal: bool, near_box: tuple[float, float, float, float]) -> list[Line]:
    """
    挑候選直線（見檔案開頭第 5 點）：同方向的直線裡，支撐度最高的 TOP_LINES 條，
    再加上中點落在 near_box（起點附近）裡、支撐度最高的 NEAR_LINES 條。
    """
    def is_this_direction(line: Line) -> bool:
        tilt = min(line.angle, 180 - line.angle) if horizontal else abs(line.angle - 90)
        return tilt < MAX_TILT_FROM_AXIS
    ranked = sorted((line for line in lines if is_this_direction(line)), key=lambda line: -line.support)
    left, top, right, bottom = near_box
    near = [line for line in ranked if left <= line.point[0] <= right and top <= line.point[1] <= bottom]
    chosen = ranked[:TOP_LINES]
    chosen += [line for line in near[:NEAR_LINES] if all(line is not other for other in chosen)]
    return chosen


def find_line_quads(pixels: np.ndarray, seed_quad: np.ndarray) -> list[LineQuad]:
    """
    在起點四邊形 seed_quad（原圖座標）附近，找由直線組成的候選四邊形（見檔案開頭第 5 點）。
    回傳最多 MAX_CANDIDATES 個，依邊的支撐度由高到低排；四邊形是原圖座標（左上、右上、右下、左下）。
    """
    image_height, image_width = pixels.shape[:2]
    x, y, w, h = cv2.boundingRect(np.round(seed_quad).astype(np.int32))
    x0, y0 = max(0, int(x - ROI_MARGIN * w)), max(0, int(y - ROI_MARGIN * h))
    x1, y1 = min(image_width, int(x + w + ROI_MARGIN * w)), min(image_height, int(y + h + ROI_MARGIN * h))
    region = pixels[y0:y1, x0:x1]
    scale = min(1.0, ROI_LONG_SIDE / max(region.shape[:2]))
    if scale < 1.0:
        region = cv2.resize(region, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape

    lines = merge_segments(detect_segments(gray, MIN_SEGMENT_RATIO * max(width, height)))
    near_box = ((x - NEAR_MARGIN * w - x0) * scale, (y - NEAR_MARGIN * h - y0) * scale,
                (x + w + NEAR_MARGIN * w - x0) * scale, (y + h + NEAR_MARGIN * h - y0) * scale)
    horizontal = _pick_lines(lines, horizontal=True, near_box=near_box)
    vertical = _pick_lines(lines, horizontal=False, near_box=near_box)
    # 搜尋範圍的邊剛好是照片的邊時，照片的邊也是候選直線
    if y0 == 0:
        horizontal.append(border_line((0, 0), (width - 1, 0)))
    if y1 == image_height:
        horizontal.append(border_line((0, height - 1), (width - 1, height - 1)))
    if x0 == 0:
        vertical.append(border_line((0, 0), (0, height - 1)))
    if x1 == image_width:
        vertical.append(border_line((width - 1, 0), (width - 1, height - 1)))

    min_area = MIN_AREA_OF_SEED * cv2.contourArea(seed_quad.astype(np.float32)) * scale * scale
    found = quads_from_lines(horizontal, vertical, (width, height), min_area)
    found.sort(key=lambda candidate: -candidate.support)
    offset = np.float32([x0, y0])
    return [LineQuad(quad=candidate.quad / scale + offset, support=candidate.support)
            for candidate in found[:MAX_CANDIDATES]]
