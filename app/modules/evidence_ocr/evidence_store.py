"""
M2 證據的存放：原圖、SHA-256、evidence_id、OCR 結果（docs/02 第 4 節、第 3 節第 1 點）。

在整體流程中的位置：

    上傳 → image_files.py 檢查 → 【這個檔案：存原圖、建立 evidence_id】
    辨識 → baseline.py 算出結果 → 【這個檔案：把 OCR 結果記下來】
    查詢 → 【這個檔案：讀出原圖資訊和最新的 OCR 結果】

目前先存成檔案（第 3 步的規定：「先存成檔案就好，資料庫之後再接」）。
欄位名稱刻意跟資料庫已經有的兩張表一樣（db/migrations/001_core_tables.sql），第 8 步接資料庫時直接對應：
    evidence：evidence_id、case_id、file_path、sha256、content_type、created_by、created_at
    ocr_results：ocr_result_id、evidence_id、case_id、model_version、review_status、data、created_at

存放位置（組長 10/4 決定）：repo 根目錄的 runtime/evidence/，已經被 .gitignore 排除，不會上傳。
每筆證據一個資料夾：

    runtime/evidence/<evidence_id>/
        original.jpg      ← 使用者上傳的原檔，一個位元組都不改（SHA-256 就是對這個檔案算的）
        record.json       ← 中繼資料，以及每一次 OCR 的結果（新的接在後面，舊的不覆蓋）

關於 EXIF 位置資料（docs/02 第 4.1 節「移除或避免展示」）：
原檔要保留才能稽核、對得上 SHA-256，所以這裡不改原檔；API 回應和頁面都不會帶出 EXIF 內容。
"""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
# 測試時會換成暫存資料夾（monkeypatch），不會寫進真的 runtime/evidence/
EVIDENCE_DIR = ROOT / "runtime" / "evidence"

RECORD_FILE = "record.json"


def _now() -> str:
    """
    現在時間（UTC、ISO 8601 格式），存進 created_at。
    精確到微秒：同一秒內連續上傳好幾張，列表才排得出先後。
    """
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _evidence_folder(evidence_id: str) -> Path:
    """某一筆證據的資料夾：runtime/evidence/<evidence_id>/"""
    return EVIDENCE_DIR / evidence_id


def _write_json_atomically(path: Path, value: dict[str, Any]) -> None:
    """
    寫 JSON 檔，而且寫到一半當掉也不會留下壞掉的檔案：
    先寫到旁邊的暫存檔，寫完整再一次換名蓋過去（os.replace 在 Windows 和 Mac 上都是一步完成）。
    """
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def save_upload(case_id: str, data: bytes, *, filename: str | None, content_type: str, extension: str,
                width: int, height: int, created_by: str, asset_id: str | None = None,
                photo_kind: str = "device") -> dict[str, Any]:
    """
    存一張剛上傳的圖片，建立新的 evidence_id，回傳這筆證據的紀錄（record）。

    參數：
        case_id      這張圖屬於哪個案件
        data         上傳的原始位元組（原封不動存下來）
        filename     使用者電腦上的檔名，只用來顯示
        content_type 依實際檔案格式判斷的類型（image_files.check_image 的結果）
        extension    存檔用的副檔名，例如 ".jpg"
        width/height 圖片寬高（像素）
        created_by   上傳的人（登入帳號）
        asset_id     選填的設備編號；只當關聯資料，不會拿來猜警報碼（docs/02 第 4.1 節）
        photo_kind   "device"（設備畫面，要辨識和覆核）或 "completion"（技師的完工照片，只存檔；組長 10/5 第 7 點）
    """
    evidence_id = str(uuid4())
    folder = _evidence_folder(evidence_id)
    folder.mkdir(parents=True, exist_ok=False)          # 新的 UUID 不會重複；真的撞到就讓它報錯
    original_path = folder / f"original{extension}"
    original_path.write_bytes(data)

    record = {
        # ---- 對應資料表 evidence ----
        "evidence_id": evidence_id,
        "case_id": case_id,
        "file_path": original_path.relative_to(ROOT).as_posix() if original_path.is_relative_to(ROOT)
                     else original_path.as_posix(),        # 存相對路徑，換電腦也對得上
        "sha256": hashlib.sha256(data).hexdigest(),
        "content_type": content_type,
        "created_by": created_by,
        "created_at": _now(),
        # ---- 額外的中繼資料（資料表沒有欄位的，接資料庫時放進 JSON 欄位或再提 migration）----
        "filename": filename,
        "size_bytes": len(data),
        "width": width,
        "height": height,
        "source": "internal_web",                           # docs/02 第 4.1 節：圖片來源只能是 internal_web
        "asset_id": asset_id,
        "photo_kind": photo_kind,
        # ---- 每一次 OCR 的結果，對應資料表 ocr_results；新的接在後面 ----
        "ocr_results": [],
        # ---- 每一次人工覆核，新的接在後面；模型的結果（ocr_results）不會被改動（docs/02 第 5.5 節）----
        "reviews": [],
    }
    _write_json_atomically(folder / RECORD_FILE, record)
    return record


def load_record(evidence_id: str) -> dict[str, Any] | None:
    """
    讀一筆證據的紀錄；找不到就回 None。

    evidence_id 會被用來組成資料夾路徑，所以先確認它是我們自己產生的 UUID 格式，
    避免有人傳 "../../" 之類的字串讀到別的檔案。
    """
    if not _looks_like_uuid(evidence_id):
        return None
    path = _evidence_folder(evidence_id) / RECORD_FILE
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def image_path(record: dict[str, Any]) -> Path:
    """這筆證據的原圖在電腦上的完整路徑。"""
    path = Path(record["file_path"])
    return path if path.is_absolute() else ROOT / path


def list_all_records() -> list[dict[str, Any]]:
    """
    列出全部證據，依上傳時間排序（舊的在前）。主管的覆核收件匣用；誰看得到哪一筆，由 access.py 另外檢查。
    目前資料量小（展示用），直接掃過每個資料夾；接資料庫後改成查 evidence 資料表。
    """
    if not EVIDENCE_DIR.is_dir():
        return []
    records = []
    for folder in EVIDENCE_DIR.iterdir():
        record = load_record(folder.name) if folder.is_dir() else None
        if record:
            records.append(record)
    return sorted(records, key=lambda record: record["created_at"])


def list_case_records(case_id: str) -> list[dict[str, Any]]:
    """列出某個案件的所有證據，依上傳時間排序（舊的在前）。"""
    return [record for record in list_all_records() if record["case_id"] == case_id]


def find_same_image(case_id: str, sha256: str) -> list[dict[str, Any]]:
    """
    同一個案件裡，原檔一模一樣（SHA-256 相同）的證據（docs/02 第 10 節：以 case_id + sha256 偵測重複上傳）。
    """
    return [record for record in list_case_records(case_id) if record["sha256"] == sha256]


def add_ocr_result(evidence_id: str, *, model_version: str, data: dict[str, Any], confidence: float | None,
                   processing_ms: int, warnings: list[str]) -> dict[str, Any]:
    """
    把一次 OCR 的結果接在這筆證據後面，回傳這次的結果（含 ocr_result_id）。

    舊的結果不覆蓋：同一張圖重跑 OCR（例如換了方法），每次都留下來，
    才能追溯「模型原始結果」（docs/02 第 5.5 節：保留模型原始結果，不得覆蓋到無法追溯）。

    參數 data 是契約第 4.2 節的欄位；confidence、processing_ms、warnings 是 API 回應外框要用的，
    一起存下來，之後查詢（GET）才能原樣回給使用者。
    """
    record = load_record(evidence_id)
    if record is None:
        raise KeyError(evidence_id)
    result = {
        # ---- 對應資料表 ocr_results ----
        "ocr_result_id": str(uuid4()),
        "evidence_id": evidence_id,
        "case_id": record["case_id"],
        "model_version": model_version,
        "review_status": "unreviewed",
        "data": data,
        "created_at": _now(),
        # ---- 回應外框要用的（接資料庫時放進 data 這個 JSON 欄位）----
        "confidence": confidence,
        "processing_ms": processing_ms,
        "warnings": warnings,
    }
    record["ocr_results"].append(result)
    _write_json_atomically(_evidence_folder(evidence_id) / RECORD_FILE, record)
    return result


def add_review(evidence_id: str, review: dict[str, Any]) -> dict[str, Any]:
    """
    把一次人工覆核接在這筆證據後面，回傳存下來的那一筆（docs/02 第 5.5 節）。

    只新增、不修改：模型的辨識結果（ocr_results）原封不動，每一次覆核（誰、什麼時候、改了什麼、為什麼）
    都留下來，才追溯得到「最後的值是模型讀的，還是人改的」。
    內容由 review.py 組好；欄位包含稽核紀錄要的 actor、role、action、before、after、時間、request_id，
    第 8 步接資料庫時，用同一份內容寫進共用的 audit log。
    """
    record = load_record(evidence_id)
    if record is None:
        raise KeyError(evidence_id)
    saved = {"review_id": str(uuid4()), "evidence_id": evidence_id, "case_id": record["case_id"],
             **review, "created_at": _now()}
    record.setdefault("reviews", []).append(saved)
    _write_json_atomically(_evidence_folder(evidence_id) / RECORD_FILE, record)
    return saved


def photo_kind(record: dict[str, Any]) -> str:
    """設備畫面照片（device）或完工照片（completion）。第 4 步以前存的照片沒有這個欄位，都是設備畫面。"""
    return record.get("photo_kind", "device")


def latest_ocr_result(record: dict[str, Any]) -> dict[str, Any] | None:
    """這筆證據最近一次的 OCR 結果；還沒跑過 OCR 就回 None。"""
    return record["ocr_results"][-1] if record["ocr_results"] else None


def _looks_like_uuid(value: str) -> bool:
    """是不是 8-4-4-4-12 的 UUID 格式（只允許十六進位數字和連字號）。"""
    parts = value.split("-")
    return ([len(part) for part in parts] == [8, 4, 4, 4, 12]
            and all(char in "0123456789abcdef" for char in value.replace("-", "").lower()))
