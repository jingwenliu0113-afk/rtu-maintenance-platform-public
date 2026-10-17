"""
M2 的 120 張核心影像：標註工具共用的部分（docs/02 第 6.3 節）。

label_app.py（在照片上點螢幕的 4 個角）和 label_sheet.py（轉成 Excel 逐張核對）都用這裡。

- 手機實拍（M2-PHONE-001～030）：照片放在 images/phone/m2_phone_001.jpg（編號跟拍攝目標一樣）。
  點出面板螢幕的 4 個角後，用透視轉換把拍攝目標上每段字的位置（reference_text_regions）換算成照片裡的框。
  拍攝目標上面板的位置照 data_factory/generators/generate_m2.py 的 LAYOUTS（frame）。
- 負例換成實拍（M2-NEG-0xx）：照片放在 images/negative/m2_negative_010.jpg（原本的 PNG 是合成圖，
  所以實拍一定要用 JPEG／WebP，才分得出來）。空白螢幕要點 4 個角，非設備畫面沒有螢幕。
- 存檔只改位置和品質，**不會**把 manual_review 改成 approved；確認要在 Excel 核對表自己填。
- 確認要對應版本（review_fingerprint：照片內容＋評分用的標註）：核對表匯回確認時記下版本；之後照片或標註改了，
  這一筆退回待核對（舊確認留在 manual_review.history），不能沿用舊確認；內容完全沒變的再次存檔保留確認。
"""

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from data_factory.common import read_jsonl, sha256_file, write_jsonl
from data_factory.generators.generate_m2 import LAYOUTS

ROOT = Path(__file__).resolve().parents[3]
M2_DIR = ROOT / "data_factory" / "releases" / "draft-v001" / "m2"
LABELS = M2_DIR / "labels.jsonl"

# docs/02 第 4.1 節：JPEG、PNG、WebP。負例原本的合成圖是 PNG，實拍不能也用 PNG，否則分不出是哪一張
PHONE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")
REAL_NEGATIVE_SUFFIXES = (".jpg", ".jpeg", ".webp")
UNSUPPORTED_SUFFIXES = (".heic", ".heif", ".dng")
MAX_PHOTO_BYTES = 10 * 1024 * 1024   # docs/02 第 4.1 節：單張上限 10 MB

QUALITY_ISSUES = ("blur", "glare", "overexposed", "skew", "cropped", "too_small", "blank")
QUALITY_STATUSES = ("readable", "needs_recapture", "unrelated")
CORNER_NAMES = ("左上", "右上", "右下", "左下")
REAL_NEGATIVE_ORIGIN = "手機實拍負例（自行拍攝，無第三方版權）"

# 組長 10/5 定案的負例替換：合成的模糊、過曝、截斷，換成實拍的「失焦或晃動」「嚴重反光」「嚴重傾斜」。
# 標註頁存檔時選這張是哪一種，negative_kind 和 quality_issues 跟著改（品質都是 needs_recapture）。
REPLACEMENT_KINDS = {"blur": "失焦或晃動（模糊）", "glare": "嚴重反光（亮斑遮住關鍵文字）", "skew": "嚴重傾斜（文字壓縮讀不出來）"}
# 原本合成負例的種類 → 換成實拍時預設選哪一種（還是可以在標註頁改）
SUGGESTED_REPLACEMENT = {"blur": "blur", "overexposed": "glare", "glare": "glare", "cropped": "skew", "skew": "skew"}


# 核對確認對應的內容：照片（檔案路徑＋SHA-256）和評分用的標註（品質、負例種類、四角、文字、警報碼、讀值與框）。
# manual_review（核對者、備註、時間）不算：只改備註不用重新核對
REVIEWED_FIELDS = ("image_id", "file_path", "quality_status", "quality_issues", "negative_kind", "ground_truth")


def load_rows(labels: Path = LABELS) -> list[dict[str, Any]]:
    return read_jsonl(labels)


def save_rows(labels: Path, rows: list[dict[str, Any]]) -> None:
    write_jsonl(labels, rows)


def copy_row(row: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(row, ensure_ascii=False))


# ---------- 核對版本 ----------

def review_fingerprint(row: dict[str, Any], module_dir: Path) -> str:
    """這一筆現在的版本：照片內容的 SHA-256＋評分用的標註。核對確認時記下來，之後不一樣就要重新核對。"""
    photo = module_dir / row["file_path"]
    content = {field: row.get(field) for field in REVIEWED_FIELDS}
    content["photo_sha256"] = sha256_file(photo) if photo.is_file() else None
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def review_is_stale(row: dict[str, Any], module_dir: Path) -> bool:
    """已確認、有記版本，但照片或標註跟確認時不一樣了（要重新核對）。"""
    review = row.get("manual_review") or {}
    return (review.get("status") == "approved" and bool(review.get("fingerprint"))
            and review["fingerprint"] != review_fingerprint(row, module_dir))


def reset_review(row: dict[str, Any], reason: str) -> dict[str, Any]:
    """退回待核對：舊確認（核對者、時間、版本）移到 history，不沿用舊時間。備註保留。"""
    updated = copy_row(row)
    review = updated["manual_review"]
    history = list(review.get("history") or [])
    history.append({"status": review.get("status"), "reviewer": review.get("reviewer"),
                    "reviewed_at": review.get("reviewed_at"), "fingerprint": review.get("fingerprint"),
                    "reset_at": datetime.now().astimezone().isoformat(timespec="seconds"), "reason": reason})
    review.update(status="pending", reviewer=None, reviewed_at=None, history=history)
    review.pop("fingerprint", None)
    return updated


def keep_or_reset_review(before: dict[str, Any], after: dict[str, Any], module_dir: Path) -> dict[str, Any]:
    """
    標註頁存檔後：已確認的這一筆，照片或評分標註跟確認時不一樣就退回待核對；完全一樣就保留確認。
    有記版本的跟確認時的版本比（照片換了也抓得到）；這個功能之前確認、沒有版本的，跟存檔前比。
    """
    review = after.get("manual_review") or {}
    if review.get("status") != "approved":
        return after
    current = review_fingerprint(after, module_dir)
    confirmed = review.get("fingerprint") or review_fingerprint(before, module_dir)
    if current == confirmed:
        return after
    return reset_review(after, "確認後在標註頁改了照片或標註（四角、品質等），要重新核對")


# ---------- 找照片 ----------

def photo_stem(row: dict[str, Any]) -> str:
    """照片的檔名（不含副檔名），例如 images/phone/m2_phone_001。已經標過、副檔名改成 .jpg 也一樣。"""
    return Path(row["file_path"]).with_suffix("").as_posix()


def find_photo(module_dir: Path, row: dict[str, Any]) -> Path | None:
    """找這筆的實拍照片；沒拍（或只有原本的合成 PNG）回 None。"""
    stem = Path(photo_stem(row))
    folder = module_dir / stem.parent
    if not folder.is_dir():
        return None
    suffixes = PHONE_SUFFIXES if row["kind"] == "phone_recapture" else REAL_NEGATIVE_SUFFIXES
    for path in sorted(folder.iterdir()):
        if path.is_file() and path.stem == stem.name and path.suffix.lower() in suffixes:
            return path
    return None


def unsupported_photo(module_dir: Path, row: dict[str, Any]) -> Path | None:
    """放了瀏覽器和 OCR 都讀不了的格式（iPhone 的 HEIC 等）時，回傳那個檔案，好提醒改用 JPEG。"""
    stem = Path(photo_stem(row))
    folder = module_dir / stem.parent
    if not folder.is_dir():
        return None
    return next((path for path in sorted(folder.iterdir())
                 if path.stem == stem.name and path.suffix.lower() in UNSUPPORTED_SUFFIXES), None)


def misnamed_photo(module_dir: Path, row: dict[str, Any]) -> Path | None:
    """
    檔名多了一個副檔名（例如 m2_phone_001.jpg.jpeg）時回傳那個檔案，好提醒改名。
    Windows 預設把副檔名藏起來，照片本來是 .jpeg、改名時又打了 .jpg，就會變成這樣（10/3 實際發生）。
    """
    stem = Path(photo_stem(row))
    folder = module_dir / stem.parent
    if not folder.is_dir():
        return None
    return next((path for path in sorted(folder.iterdir())
                 if path.is_file() and path.name.count(".") >= 2 and path.name.split(".")[0] == stem.name), None)


def duplicates(rows: list[dict[str, Any]], module_dir: Path) -> dict[str, str]:
    """跟前面某一張一模一樣的圖：{後面那張的 image_id: 第一次出現的 image_id}（docs/02 第 6.2 節）。"""
    first_seen: dict[str, str] = {}
    repeated: dict[str, str] = {}
    for row in rows:
        path = module_dir / row["file_path"]
        if row.get("file_status") != "ready" or not path.is_file():
            continue
        digest = sha256_file(path)
        if digest in first_seen:
            repeated[row["image_id"]] = first_seen[digest]
        else:
            first_seen[digest] = row["image_id"]
    return repeated


def is_labeling_target(row: dict[str, Any], module_dir: Path, repeated: dict[str, str]) -> bool:
    """要在照片上標的：30 張手機實拍，以及要換成實拍（重複的、已經放了實拍照片或已經標過）的負例。"""
    if row["kind"] == "phone_recapture":
        return True
    if row["kind"] != "negative":
        return False
    return row["image_id"] in repeated or row.get("synthetic") is False or find_photo(module_dir, row) is not None


def is_labeled(row: dict[str, Any]) -> bool:
    if row["kind"] == "phone_recapture":
        return row.get("file_status") == "ready" and row["ground_truth"].get("bbox_pending_human_label") is False
    return row.get("synthetic") is False and row.get("file_status") == "ready"


def chooses_replacement_kind(row: dict[str, Any]) -> bool:
    """
    這一筆負例要不要在標註頁選「模糊／反光／傾斜」：空白螢幕、非設備畫面不用，其他負例都要。
    第二次獨立驗收（acceptance-v002）的負例種類照拍攝清單固定（negative_kind_fixed），也不用選。
    """
    return (row["kind"] == "negative" and row.get("negative_kind") not in ("blank", "unrelated")
            and not row.get("negative_kind_fixed"))


def needs_corners(row: dict[str, Any]) -> bool:
    """非設備畫面沒有螢幕（screen_region=null），其他都要點 4 個角（截斷負例另外可以選沒有完整四角，見下面）。"""
    return not (row["kind"] == "negative" and row.get("negative_kind") == "unrelated")


# 截斷負例照清單只拍到螢幕一角：螢幕沒有完整拍進照片，點不出真的 4 個角。
# 存成 screen_region=null，另外記 screen_region_status，看得出是「沒有完整四角」而不是忘了標
NOT_FULLY_VISIBLE = "not_fully_visible"


def allows_missing_corners(row: dict[str, Any]) -> bool:
    """可以選「沒有完整四角」的：負例種類照拍攝清單固定（acceptance-v002）的截斷負例。其他照片照舊要點 4 個角。"""
    return row["kind"] == "negative" and row.get("negative_kind") == "cropped" and bool(row.get("negative_kind_fixed"))


def display_target(module_dir: Path, row: dict[str, Any]) -> Path | None:
    """拍攝時要全螢幕顯示的圖：手機實拍是拍攝目標；拍某個目標畫面的負例（acceptance-v002）是那個目標；空白螢幕負例是原本那張合成 PNG。"""
    if row["kind"] == "phone_recapture" or row.get("capture_target_path"):
        return module_dir / row["capture_target_path"]
    if row.get("negative_kind") == "blank":
        path = module_dir / f"{photo_stem(row)}.png"
        return path if path.is_file() else None
    return None


# ---------- 透視轉換 ----------

def screen_frame(row: dict[str, Any]) -> list[list[int]]:
    """拍攝目標上面板的 4 個角（左上、右上、右下、左下）。版面看 screen_template_id 的第一個字母。"""
    x, y, width, height = LAYOUTS[row["screen_template_id"][0]]["frame"]
    return [[x, y], [x + width, y], [x + width, y + height], [x, y + height]]


def _solve(matrix: list[list[float]], values: list[float]) -> list[float]:
    """高斯消去法（部分選主元）。label_photo.html 的 JavaScript 用同一套算法，畫面上預覽的框才會跟存下來的一樣。"""
    size = len(values)
    rows = [list(line) + [value] for line, value in zip(matrix, values)]
    for col in range(size):
        pivot = max(range(col, size), key=lambda r: abs(rows[r][col]))
        rows[col], rows[pivot] = rows[pivot], rows[col]
        if abs(rows[col][col]) < 1e-12:
            raise ValueError("這 4 個點圍不成四邊形，算不出透視轉換")
        for r in range(size):
            if r != col:
                factor = rows[r][col] / rows[col][col]
                for k in range(col, size + 1):
                    rows[r][k] -= factor * rows[col][k]
    return [rows[i][size] / rows[i][i] for i in range(size)]


def homography(src: list[list[float]], dst: list[list[float]]) -> list[float]:
    """把 src 的 4 個點對到 dst 的 4 個點的透視轉換（8 個係數，第 9 個固定是 1）。"""
    matrix, values = [], []
    for (x, y), (u, v) in zip(src, dst):
        matrix.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        values.append(u)
        matrix.append([0, 0, 0, x, y, 1, -v * x, -v * y])
        values.append(v)
    return _solve(matrix, values)


def project(h: list[float], x: float, y: float) -> tuple[float, float]:
    w = h[6] * x + h[7] * y + 1
    return (h[0] * x + h[1] * y + h[2]) / w, (h[3] * x + h[4] * y + h[5]) / w


def project_box(h: list[float], box: list[int], width: int, height: int) -> list[int]:
    """拍攝目標上的 bbox → 照片裡的 4 個角 → 取外框（跟合成圖一樣是 [x0, y0, x1, y1]），超出照片的部分切掉。"""
    x0, y0, x1, y1 = box
    points = [project(h, x, y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return [max(0, round(min(xs))), max(0, round(min(ys))), min(width, round(max(xs))), min(height, round(max(ys)))]


def check_corners(corners: Any, width: int, height: int) -> list[str]:
    """4 個角要在照片裡、照「左上 → 右上 → 右下 → 左下」的順序（順時針）、圍成凸四邊形。"""
    if not isinstance(corners, list) or len(corners) != 4 or not all(
            isinstance(p, list) and len(p) == 2 and all(isinstance(v, (int, float)) for v in p) for p in corners):
        return ["要點滿螢幕的 4 個角"]
    problems = []
    for name, (x, y) in zip(CORNER_NAMES, corners):
        if not (0 <= x <= width and 0 <= y <= height):
            problems.append(f"{name}的點在照片外面")
    # 圖片座標 y 往下，順時針時每個轉角的外積都是正的；有負的代表順序點錯或四邊形交叉
    for i in range(4):
        (ax, ay), (bx, by), (cx, cy) = corners[i], corners[(i + 1) % 4], corners[(i + 2) % 4]
        if (bx - ax) * (cy - by) - (by - ay) * (cx - bx) <= 0:
            problems.append("4 個角的順序不對：請照左上、右上、右下、左下的順序點（以面板上的字為準）")
            break
    return problems


# ---------- 存回標註 ----------

def reading_text(reading: dict[str, Any]) -> str:
    """跟 generate_m2.py 畫在面板上的字一樣，例如「SAT 12.4 C」「OAD 35 %」。"""
    value = reading["value"]
    shown = f"{value:.1f}" if isinstance(value, float) else str(value)
    return f"{reading['name']} {shown} {reading['unit']}"


def check_box_overrides(overrides: Any, texts: list[str], width: int, height: int) -> list[str]:
    """
    檢查網頁送來的「手動調整文字框」。格式：{"SAT 12.4 C": [x0, y0, x1, y1], ...}

    - 名稱（字典的 key）一定要是這張圖原本就有的文字段，不能憑空多一個框
    - 框要在照片裡面，而且左上角要在右下角的左上方（寬高都大於 0）
    """
    if not isinstance(overrides, dict):
        return ["手動調整的文字框格式讀不懂，請重新整理頁面"]
    problems = []
    for text, box in overrides.items():
        if text not in texts:
            problems.append(f"「{text}」不是這張圖的文字段，不能手動加框")
            continue
        if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box)):
            problems.append(f"「{text}」的框格式不對")
            continue
        x0, y0, x1, y1 = box
        if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
            problems.append(f"「{text}」的框超出照片，或寬高是 0")
    return problems


def apply_photo_label(row: dict[str, Any], photo_relative: str, corners: list[list[float]] | None,
                      width: int, height: int, quality_status: str | None = None,
                      quality_issues: list[str] | None = None,
                      box_overrides: dict[str, list[float]] | None = None,
                      negative_kind: str | None = None,
                      no_full_corners: bool = False) -> tuple[dict[str, Any], list[str]]:
    """
    把網頁上點的 4 個角存回這一筆。回傳 (更新後的資料, 問題)；有問題就不套用。

    手機實拍：screen_region、text_regions、readings 的 bbox 換成照片裡的位置，bbox_pending_human_label 改 false。
    負例實拍：screen_region（非設備畫面為 null）、來源改成實拍。
    兩種都不動 manual_review：確認要在 Excel 核對表自己填。

    negative_kind：替換成實拍的負例是哪一種（blur／glare／skew，組長 10/5 定案）；空白螢幕、非設備畫面不用給。
    no_full_corners：截斷負例的螢幕沒有完整拍進照片（allows_missing_corners）：不點角，screen_region 存 null、
    screen_region_status 記 not_fully_visible。之後又點了 4 個角，這個註記就拿掉。
    box_overrides：使用者在網頁上手動拖過的文字框（只有手機實拍有）。
    透視轉換假設螢幕是平的，對著曲面螢幕拍、或鏡頭有廣角變形時，自動算出的框會偏，所以允許逐個調整。
    調整過的那一段會多一個 "bbox_adjusted": true，看得出哪些框是人調的、哪些是自動算的。
    """
    problems: list[str] = []
    if width <= 0 or height <= 0:
        problems.append("讀不到照片的寬高，請重新整理頁面")
    if no_full_corners:
        if not allows_missing_corners(row):
            problems.append("只有截斷的負例可以選「沒有完整四角」；其他照片請點螢幕的 4 個角")
        elif corners:
            problems.append("選了「沒有完整四角」就不用點角；要點角請先取消勾選")
    elif needs_corners(row):
        problems += check_corners(corners, width, height) if not problems else []
    elif corners:
        problems.append("非設備畫面沒有螢幕，不用點角")
    issues = list(dict.fromkeys(quality_issues or []))
    unknown = [issue for issue in issues if issue not in QUALITY_ISSUES]
    if unknown:
        problems.append(f"品質問題只能用 {'、'.join(QUALITY_ISSUES)}：{'、'.join(unknown)}")
    if row["kind"] == "phone_recapture" and quality_status != "readable":
        # 手機實拍這 30 張是「看得清楚、但有角度／距離／亮度／反光變化」的照片；拍壞了就重拍，不要改成負例
        problems.append("手機實拍要是看得清楚的照片（readable）；拍到看不清楚，請重拍這一張")
    overrides = box_overrides or {}
    if row["kind"] == "phone_recapture":
        texts = [region["text"] for region in row["ground_truth"]["reference_text_regions"]]
        problems += check_box_overrides(overrides, texts, width, height)
    elif overrides:
        problems.append("負例沒有文字框，不能手動調整")
    if chooses_replacement_kind(row) and negative_kind not in REPLACEMENT_KINDS:
        problems.append(f"請選這張負例是哪一種：{'、'.join(REPLACEMENT_KINDS.values())}")
    if problems:
        return row, problems

    updated = copy_row(row)
    truth = updated["ground_truth"]
    updated["file_path"] = photo_relative
    updated["file_status"] = "ready"
    corners_int = [[round(x), round(y)] for x, y in corners] if corners and not no_full_corners else None
    truth["screen_region"] = corners_int
    if no_full_corners:
        truth["screen_region_status"] = NOT_FULLY_VISIBLE
    else:
        truth.pop("screen_region_status", None)

    if row["kind"] == "phone_recapture":
        # 1. 先用透視轉換，把拍攝目標上每段字的位置換算成照片裡的框
        h = homography(screen_frame(row), corners)
        regions = [{"text": region["text"], "bbox": project_box(h, region["bbox"], width, height)}
                   for region in truth["reference_text_regions"]]
        # 2. 有手動調整過的，用手動的框取代自動算的，並註記是人調的
        for region in regions:
            if region["text"] in overrides:
                region["bbox"] = [round(value) for value in overrides[region["text"]]]
                region["bbox_adjusted"] = True
        truth["text_regions"] = regions
        # 3. 讀值的 bbox 跟同一段文字的框一致（例如讀值 SAT 用「SAT 12.4 C」那一段的框）
        boxes = {region["text"]: region["bbox"] for region in regions}
        for reading in truth["readings"]:
            box = boxes.get(reading_text(reading))
            if box is None:
                return row, [f"找不到讀值「{reading_text(reading)}」在拍攝目標上的位置"]
            reading["bbox"] = box
        truth["bbox_pending_human_label"] = False
        updated["quality_status"] = "readable"
        updated["quality_issues"] = issues
    else:
        # 負例的品質照負例種類（空白 → needs_recapture＋blank；非設備 → unrelated），之後可以在核對表改
        updated["synthetic"] = False
        updated["origin"] = REAL_NEGATIVE_ORIGIN
        updated["augmentation"] = None
        # 拍攝批次：draft-v001 照 split（holdout 是另一批）；新批次（acceptance-v002）本來就寫好，保留
        updated["capture_batch"] = row.get("capture_batch") or ("holdout" if row["split"] == "holdout" else "development")
        if chooses_replacement_kind(row):
            # 模糊／反光／傾斜：種類和品質問題都照選的改；都是人也讀不出關鍵文字，所以要重拍
            updated["negative_kind"] = negative_kind
            updated["quality_status"] = "needs_recapture"
            updated["quality_issues"] = [negative_kind]
        elif issues:
            updated["quality_issues"] = list(dict.fromkeys(updated["quality_issues"] + issues))
    return updated, []


# ---------- 照片的 GPS 位置資料 ----------

def exif_has_gps(path: Path) -> bool:
    """JPEG 的 EXIF 裡有沒有 GPS 位置（docs/02 第 4.1 節：避免展示不必要的位置資料）。只看 IFD0 有沒有 GPSInfo 標籤。"""
    data = path.read_bytes()
    if data[:2] != b"\xff\xd8":
        return False
    offset = 2
    while offset + 4 <= len(data) and data[offset] == 0xFF:
        marker = data[offset + 1]
        length = int.from_bytes(data[offset + 2:offset + 4], "big")
        if marker == 0xE1 and data[offset + 4:offset + 10] == b"Exif\x00\x00":
            tiff = data[offset + 10:offset + 2 + length]
            order = "little" if tiff[:2] == b"II" else "big"
            ifd = int.from_bytes(tiff[4:8], order)
            if ifd + 2 > len(tiff):
                return False
            count = int.from_bytes(tiff[ifd:ifd + 2], order)
            for i in range(count):
                entry = ifd + 2 + i * 12
                if int.from_bytes(tiff[entry:entry + 2], order) == 0x8825:
                    return True
            return False
        if marker == 0xDA:   # 影像資料開始，後面沒有 EXIF 了
            return False
        offset += 2 + length
    return False
