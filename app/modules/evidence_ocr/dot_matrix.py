"""
M2 改良版：用「5×7 點陣字型模板比對」重新認讀值和警報碼的字（docs/02 第 7.2 節第 2、3 點）。

在整體流程中的位置：

    Tesseract 讀出整個畫面 → 找到「SAT／RAT／OAD／ALARM」後面那個字 → 【這個檔案：把那個字切成一個個字元，
    每個字元跟標準字形比對】 → 用比對結果和比對的把握度當這個欄位的值和信心 → parsing.py

為什麼需要（第 5 步開發組的發現，見 TODO.md）：
    面板用的是 5×7 點陣字型，0 中間有一條斜線（Ø）。Tesseract 不認得這種字型：
    數值裡有 0 的讀值 37 筆全錯（12.0 → 12.8）、E07 只對 1/14、E23 只對 2/13（3 讀成 S），
    而且讀錯時的信心跟讀對的差不多，信心門檻擋不掉。

方法：模板比對（template matching）
    點陣螢幕（電子看板、設備面板）的字是固定的格子圖案，傳統做法就是拿已知字型的每個字形當「模板」，
    看切出來的字最像哪一個。步驟：
      1. 切字（segment）：在 Tesseract 給的那個字的框裡，用 Otsu 黑白化（只看這一小塊），
         用連通元件把相連的筆畫算成一塊；水平方向重疊一半以上的合併（同一個字斷成好幾塊）。
         小數點用「矮、窄、貼著底」判斷，負號用「矮、寬、在中間高度、而且是第一個」判斷，這兩種不拿去比對。
      2. 比對（_match）：每個字元和每個候選模板都縮放成 20×28，算「1 − 平均絕對差」當相似度，
         再扣掉寬高比的差距（例如 1 很窄、0 很寬）。
      3. 格式限制（領域白名單，docs/02 第 7.2 節第 3 點）：讀值只在 0～9 裡比（小數點、負號另外判斷）；單位只在 C、% 裡比；
         警報碼只接受「E＋兩位數字」（3 個字元）或「NONE」（4 個字元）兩種格式。
         這是在「認字的時候」就限制候選字，不是先讀出 E@? 再用規則改成 E07：每個字元都是照它的像素比出來的，
         比不像就給低信心、不輸出。
      4. 把握度：相似度最高的那個當答案；如果第一名和第二名差不到 MIN_MARGIN，信心照比例降低
         （兩個候選都差不多像，代表沒把握）。整個字的信心＝裡面最低的那個字元。

定位（組長 10/10 第 D 點；docs/02 第 7.2 節第 7 點）：
    這是改良版「新增的辨識方法」，不是對 Tesseract 結果的後處理。Tesseract 原文照樣保留在 raw_text；
    每個重新認的字（原字、候選字、信心、原圖位置、版本、有沒有採用）都記在 data.text_rereads。

字型來源與限制（要寫進報告）：
    模板是面板字型的點陣定義，抄自 data_factory/generators/generate_m2.py 的 FONT（只抄用得到的字元）。
    這等於「事先知道設備用哪一種點陣字型」，像換一台設備要先設定它的字型一樣；
    換成別的廠牌、別的字型，要換這張表。開發組（development）用來設計切字與比對規則，
    信心門檻仍由 calibrate.py 用驗證組選；鎖定測試組（holdout）沒有用到。

修正 1（2026-10-09）：名稱也用模板比對（read_name）
    development 有 19 筆讀值沒輸出，是因為 Tesseract 把名稱讀錯（OAD 12、SAT 4、RAT 3；O 常被讀成 0），
    程式找不到名稱，後面的數值就沒被重認。所以 Tesseract 讀出的短字，也拿來比對是不是 SAT／RAT／OAD：
    切出來要剛好 3 個字元，而且每個位置的字母都要比「其他所有字母和數字」更像（例如第一個位置的 O 要贏過 0、Q、D…），
    才算是那個名稱。這是看像素認出來的，不是把 0AD 改成 OAD：真的寫著 0AD（零）的圖會被拒絕（測試有這一項）。

修正 2（2026-10-09）：等寬切字（_split_touching、_local_bottom）
    手機照片糊掉時相鄰的字會黏成一塊（22.0 認成 2.0），整行是斜的時小數點會被當成雜點（25.0 認成 250）。
    字型每個字固定占 6 格寬，所以太寬的一塊照字距切開；小數點改跟左右兩個字的底部比高度。

修正 3（2026-10-09）：分出黏在數值上的單位（read_value 的最後一個字元）
    Tesseract 把「22.5 C」讀成一個字時，模板原本只拿數字比，C 被認成 2 或 6（22.52、12.46），整筆沒輸出。
    改成最後一個字元也跟 C、% 比，比較像單位就分出來。另外單位那個字被讀成 3 個字元（例如「(fe」）時也重認。

為什麼不是骨架化（skeletonization）：
    骨架化可以分析端點、分岔點、洞的位置（例如 Ø 的分岔點在對角、8 的在腰部），但手機照片上的字只有十幾～四十像素高，
    骨架容易長出雜枝；這個字型的格子是已知的，直接比整個字形比較直接、也比較穩。
"""

from dataclasses import dataclass, field

import cv2
import numpy as np

# 版本：模板、切字或比對規則改了就改版號，會寫進 model_version
DOT_MATRIX_VERSION = "dotmatrix-v4"

# 面板的 5×7 點陣字型（抄自 data_factory/generators/generate_m2.py 的 FONT）：% 、0～9、A～Z。
# 小數點、負號不比模板（看形狀和位置）。A～Z 全部放進來，是為了認名稱時「每個位置要比其他所有字母和數字都像」才算數（修正 1）。
FONT_5X7: dict[str, tuple[str, ...]] = {
    "%": ("11001", "11010", "00100", "01000", "10110", "00110", "00000"),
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

# 每一種欄位的字元白名單
DIGITS = "0123456789"
UNIT_CHARS = "C%"
# 讀值的名稱（修正 1）；每個位置要跟「所有字母＋數字」比，該位置的字母要贏
READING_NAMES = ("SAT", "RAT", "OAD")
NAME_RIVALS = DIGITS + "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

# 比對時把字元和模板都縮放成這個大小（寬, 高），7:5 左右，跟字型的比例接近
MATCH_SIZE = (20, 28)
# 寬高比差距的權重：相似度扣掉 0.5 × |寬高比差|（縮成同樣大小後，窄的 1 和寬的字形狀可能變得很像，靠寬高比分開）
ASPECT_WEIGHT = 0.5
# 第一名和第二名的相似度差不到這個值，就照比例降低信心
# （開發組：認錯的 4 個字差距都 ≤ 0.056；合成畫面認對的最小差距 0.066）
MIN_MARGIN = 0.06
# 小數點：高度小於字高的 45%、寬度小於字高的 50%、底部貼著整排字的底
DOT_MAX_HEIGHT_RATIO = 0.45
DOT_MAX_WIDTH_RATIO = 0.5
# 負號：高度小於字高的 30%、寬度至少字高的 40%、中心在整排字的中間高度附近
MINUS_MAX_HEIGHT_RATIO = 0.3
MINUS_MIN_WIDTH_RATIO = 0.4
# 等寬切字（修正 2）：字型每個字占 6 格寬（5 格字＋1 格空隙），也就是一個「字距」。
# 一塊超過 1.25 個字距寬，就當成好幾個字黏在一起（單一個字約 5/6 ≈ 0.83 字距，黏住的兩個字約 11/6 ≈ 1.83 字距）。
# 字距優先用同一行名稱的寬度量（line_pitch）；量不到時用字高估計（字高 ÷ 7 × 6），但畫面被橫向拉寬時會估太小
# （development PHONE-010：單一個字就有 7.4～7.7 格寬，用字高估會被誤切）。
PITCH_CELLS = 6
SPLIT_MIN_WIDTH_PITCHES = 1.25
# 比字高一半還矮、又不是小數點或負號的小塊當雜點丟掉
NOISE_MAX_HEIGHT_RATIO = 0.5


@dataclass
class Glyph:
    """切出來的一塊：kind 是 "char"（要比對的字元）、"dot"（小數點）或 "minus"（負號）；image 是黑白圖（字是白色）。"""
    kind: str
    image: np.ndarray


@dataclass
class TokenReading:
    """
    一個字（例如 "12.0"、"E07"）重新認的結果。

    text        認出來的字；認不出來（切字失敗、不符合格式）時是 None
    confidence  0～1，裡面最沒把握的那個字元
    details     每個字元的比對結果（第一名、相似度、跟第二名的差距），追溯用
    """
    text: str | None
    confidence: float
    details: list[dict] = field(default_factory=list)


def _template_image(char: str, cell: int = 8) -> np.ndarray:
    """把 5×7 點陣畫成圖（每一格 cell×cell 像素），再裁掉四周沒有點的地方（跟切出來的字一樣只留筆畫範圍）。"""
    image = np.zeros((7 * cell, 5 * cell), np.uint8)
    for y, line in enumerate(FONT_5X7[char]):
        for x, bit in enumerate(line):
            if bit == "1":
                image[y * cell:(y + 1) * cell, x * cell:(x + 1) * cell] = 255
    ys, xs = np.nonzero(image)
    return image[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


TEMPLATES = {char: _template_image(char) for char in FONT_5X7}


def _normalize(image: np.ndarray) -> np.ndarray:
    return cv2.resize(image, MATCH_SIZE, interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0


def _similarity(glyph: np.ndarray, template: np.ndarray) -> float:
    """相似度＝1 − 平均絕對差（兩張都縮成 20×28、0～1），再扣掉寬高比的差距。"""
    difference = float(np.abs(_normalize(glyph) - _normalize(template)).mean())
    aspect_gap = abs(glyph.shape[1] / glyph.shape[0] - template.shape[1] / template.shape[0])
    return 1.0 - difference - ASPECT_WEIGHT * aspect_gap


def _match(glyph: np.ndarray, allowed: str) -> dict:
    """在 allowed 這幾個字元裡找最像的；回傳第一名、相似度、跟第二名的差距、信心。"""
    ranked = sorted(((_similarity(glyph, TEMPLATES[char]), char) for char in allowed), reverse=True)
    best_score, best_char = ranked[0]
    margin = best_score - ranked[1][0] if len(ranked) > 1 else 1.0
    confidence = max(0.0, min(1.0, best_score)) * min(1.0, margin / MIN_MARGIN)
    return {"char": best_char, "score": round(best_score, 4), "margin": round(margin, 4),
            "confidence": round(confidence, 4)}


def _binarize(gray: np.ndarray) -> np.ndarray:
    """Otsu 黑白化（只看這一小塊，不受整張照片亮度影響）；占少數的那一群是字，統一成白字黑底。"""
    blurred = cv2.GaussianBlur(gray, (3, 3), 0)
    _, binary = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return 255 - binary if (binary > 0).mean() > 0.5 else binary


def segment(gray: np.ndarray, pitch: float | None = None) -> list[Glyph]:
    """
    把一個字（例如 "12.0" 的那一小塊灰階圖）切成一個個字元，由左到右。做法見檔案開頭第 1 點。
    """
    binary = _binarize(gray)
    count, _, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    boxes = [list(stats[i, :4]) for i in range(1, count) if stats[i, cv2.CC_STAT_AREA] >= 3]
    if not boxes:
        return []
    tallest = max(box[3] for box in boxes)
    boxes = [box for box in boxes if box[2] <= 3 * tallest]      # 很扁很長的（框線、底線）不是字
    if not boxes:
        return []
    boxes.sort(key=lambda box: box[0])

    merged: list[list[int]] = []
    for box in boxes:
        if merged:
            last = merged[-1]
            overlap = min(last[0] + last[2], box[0] + box[2]) - max(last[0], box[0])
            if overlap > 0.5 * min(last[2], box[2]):                # 同一個字斷成上下好幾塊
                x0, y0 = min(last[0], box[0]), min(last[1], box[1])
                x1 = max(last[0] + last[2], box[0] + box[2])
                y1 = max(last[1] + last[3], box[1] + box[3])
                merged[-1] = [x0, y0, x1 - x0, y1 - y0]
                continue
        merged.append(box)

    tallest = max(box[3] for box in merged)
    merged = _split_touching(binary, merged, tallest, pitch)
    top = min(box[1] for box in merged)
    bottom = max(box[1] + box[3] for box in merged)
    middle = (top + bottom) / 2
    chars = [box for box in merged if box[3] >= NOISE_MAX_HEIGHT_RATIO * tallest]
    glyphs = []
    for x, y, w, h in merged:
        image = binary[y:y + h, x:x + w]
        if (h < DOT_MAX_HEIGHT_RATIO * tallest and w < DOT_MAX_WIDTH_RATIO * tallest
                and y + h >= _local_bottom(chars, x + w / 2, bottom) - 0.2 * tallest):
            glyphs.append(Glyph("dot", image))
        elif (not glyphs and h < MINUS_MAX_HEIGHT_RATIO * tallest and w >= MINUS_MIN_WIDTH_RATIO * tallest
              and abs((y + h / 2) - middle) < 0.2 * tallest):
            glyphs.append(Glyph("minus", image))
        elif h < NOISE_MAX_HEIGHT_RATIO * tallest:
            continue
        else:
            glyphs.append(Glyph("char", image))
    return glyphs


def _local_bottom(chars: list[list[int]], center_x: float, fallback: int) -> float:
    """
    小數點附近的「底線」（修正 2）：左右最靠近的兩個字元底部的平均。
    整行是斜的時（手機照片轉正後還殘留一點傾斜），小數點要跟旁邊的字比，不能跟整排最低的字比
    （development PHONE-012：25.0 的小數點比最左邊的 2 高，被當成雜點丟掉，認成 250）。
    """
    left = [box for box in chars if box[0] + box[2] / 2 < center_x]
    right = [box for box in chars if box[0] + box[2] / 2 > center_x]
    near = ([max(left, key=lambda box: box[0])] if left else []) + ([min(right, key=lambda box: box[0])] if right else [])
    if not near:
        return fallback
    return sum(box[1] + box[3] for box in near) / len(near)


def _split_touching(binary: np.ndarray, boxes: list[list[int]], tallest: int,
                    pitch: float | None = None) -> list[list[int]]:
    """
    等寬切字（修正 2）：太寬的一塊，照字型的固定字距切開。

    這個字型每個字占 6 格寬（5 格字＋1 格空隙）、7 格高。「字距」優先用傳進來的 pitch（同一行名稱量到的），
    沒有的話用字高估計（字高 ÷ 7 × 6）。手機照片糊掉時，相鄰兩個字會黏成一塊
    （development PHONE-006：22.0 的兩個 2 黏成一塊，認成 2.0）。一塊寬度超過 1.25 個字距，就當成好幾個字：
      1. 估計有幾個字：k = round((寬 + 1 格) ÷ 字距)，至少 2 個
      2. 照等寬算出每個切點的位置，再在切點左右 1 格內，找「直的一整排白色像素最少」的那一行切（字跟字的縫）
      3. 每一段再裁掉上下左右沒有筆畫的地方
    """
    pitch = pitch or tallest / 7 * PITCH_CELLS
    gap = pitch / PITCH_CELLS                            # 一格（字跟字之間的空隙）
    result: list[list[int]] = []
    for x, y, w, h in boxes:
        if h < NOISE_MAX_HEIGHT_RATIO * tallest or w <= SPLIT_MIN_WIDTH_PITCHES * pitch:
            result.append([x, y, w, h])
            continue
        count = max(2, round((w + gap) / pitch))
        char_width = (w - (count - 1) * gap) / count
        columns = (binary[y:y + h, x:x + w] > 0).sum(axis=0)
        cuts = [0]
        for index in range(1, count):
            nominal = int(round(index * (char_width + gap) - gap / 2))
            low, high = max(cuts[-1] + 1, nominal - int(gap)), min(w - 1, nominal + int(gap))
            cuts.append(low + int(np.argmin(columns[low:high + 1])) if high >= low else nominal)
        cuts.append(w)
        for left, right in zip(cuts, cuts[1:]):
            piece = binary[y:y + h, x + left:x + right]
            ys, xs = np.nonzero(piece)
            if xs.size:
                result.append([x + left + int(xs.min()), y + int(ys.min()),
                               int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)])
    return result


def line_pitch(gray: np.ndarray, characters: int) -> float | None:
    """
    用一個「字數已知」的字（例如名稱 SAT 是 3 個字、ALARM 是 5 個字）量這一行的字距（修正 2）。
    n 個字的筆畫寬度 ＝ n 個字距 − 1 格空隙 ＝ (n − 1/6) 個字距，所以 字距 ＝ 筆畫寬度 ÷ (n − 1/6)。
    畫面被橫向拉寬、壓窄時，這樣量出來的字距跟著變，比用字高估計準。量不到（沒有筆畫）回 None。
    """
    _, xs = np.nonzero(_binarize(gray))
    if xs.size == 0 or characters < 1:
        return None
    return float(xs.max() - xs.min() + 1) / (characters - 1 / PITCH_CELLS)


def read_value(gray: np.ndarray, pitch: float | None = None) -> TokenReading:
    """
    認讀值（例如 "12.0"、"-3.5"、"35"）：字元只在 0～9 裡比，小數點和負號靠位置和形狀判斷。pitch 見 segment。

    修正 3：Tesseract 常把「22.5 C」讀成一個字，單位黏在數值後面。所以最後一個字元另外跟單位（C、%）比，
    比較像單位就分出來，回傳「22.5C」（parsing.py 的規則本來就接受數值和單位黏在一起）。
    這個判斷的把握度＝單位贏數字多少（差不到 MIN_MARGIN 就按比例降信心）。
    """
    glyphs = segment(gray, pitch)
    chars = [glyph for glyph in glyphs if glyph.kind == "char"]
    if not chars or len([g for g in glyphs if g.kind == "dot"]) > 1:
        return TokenReading(None, 0.0)
    text, details = "", []
    for index, glyph in enumerate(glyphs):
        if glyph.kind in ("dot", "minus"):
            text += "." if glyph.kind == "dot" else "-"
            continue
        result = _match(glyph.image, DIGITS)
        if index == len(glyphs) - 1 and len(chars) >= 2:
            unit = _match(glyph.image, UNIT_CHARS)
            lead = unit["score"] - result["score"]
            if lead > 0:                                    # 最後一個字元比較像 C 或 %：當成黏住的單位
                result = {**unit, "confidence": round(unit["confidence"] * min(1.0, lead / MIN_MARGIN), 4),
                          "unit_vs_digit": round(lead, 4)}
        text += result["char"]
        details.append(result)
    number = text.rstrip(UNIT_CHARS)
    if not number or number == "-" or number.lstrip("-").startswith(".") or number.endswith("."):
        return TokenReading(None, 0.0, details)
    return TokenReading(text, min(item["confidence"] for item in details), details)


def read_unit(gray: np.ndarray, pitch: float | None = None) -> TokenReading:
    """認單位：只能是一個字元，C 或 %。"""
    chars = [glyph for glyph in segment(gray, pitch) if glyph.kind == "char"]
    if len(chars) != 1:
        return TokenReading(None, 0.0)
    result = _match(chars[0].image, UNIT_CHARS)
    return TokenReading(result["char"], result["confidence"], [result])


def read_alarm(gray: np.ndarray, pitch: float | None = None) -> TokenReading:
    """
    認警報碼：只接受兩種格式。3 個字元 → 第 1 個比 E（跟 0～9 一起比，要 E 贏才算）、後 2 個比 0～9；
    4 個字元 → 照 N、O、N、E 的位置比（要每個位置都是該字母贏才算 NONE）。其他字元數 → 認不出來。
    """
    chars = [glyph for glyph in segment(gray, pitch) if glyph.kind == "char"]
    if len(chars) == 3:
        first = _match(chars[0].image, "E" + DIGITS)
        rest = [_match(glyph.image, DIGITS) for glyph in chars[1:]]
        details = [first, *rest]
        if first["char"] != "E":
            return TokenReading(None, 0.0, details)
        return TokenReading("E" + "".join(item["char"] for item in rest),
                            min(item["confidence"] for item in details), details)
    if len(chars) == 4:
        details = [_match(glyph.image, expected + DIGITS) for glyph, expected in zip(chars, "NONE")]
        if "".join(item["char"] for item in details) != "NONE":
            return TokenReading(None, 0.0, details)
        return TokenReading("NONE", min(item["confidence"] for item in details), details)
    return TokenReading(None, 0.0)


def read_name(gray: np.ndarray) -> TokenReading:
    """
    認讀值的名稱（修正 1）：只接受 SAT、RAT、OAD。
    切出來要剛好 3 個字元；每個字元都跟「所有字母和數字」比，三個第一名接起來剛好是其中一個名稱才算。
    不是 → None、信心 0（例如真的寫著 0AD 的圖，第一個字元會是 0 贏，就不算 OAD）。
    """
    chars = [glyph for glyph in segment(gray) if glyph.kind == "char"]
    if len(chars) != 3:
        return TokenReading(None, 0.0)
    details = [_match(glyph.image, NAME_RIVALS) for glyph in chars]
    text = "".join(item["char"] for item in details)
    if text not in READING_NAMES:
        return TokenReading(None, 0.0, details)
    return TokenReading(text, min(item["confidence"] for item in details), details)
