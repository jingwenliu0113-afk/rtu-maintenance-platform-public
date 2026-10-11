"""
M2 證據的存放：原圖、SHA-256、evidence_id、OCR 結果、人工覆核（docs/02 第 4 節、第 5.5 節）。

在整體流程中的位置：

    上傳 → image_files.py 檢查 → 【這個檔案：存原圖、建立 evidence_id】
    辨識 → improved.py／baseline.py 算出結果 → 【這個檔案：把 OCR 結果記下來】
    覆核 → review.py 組好內容 → 【這個檔案：把覆核記下來】
    查詢 → 【這個檔案：讀出原圖資訊、每次 OCR 結果和覆核】

第 8 步（組長 10/10）：共用資料庫是唯一的帳本，M3、M4、M5 也查得到（db/migrations/001、008）：
    evidence      一張照片一列（metadata 放檔名、大小、寬高等；revision 是修訂版號）
    ocr_results   一次辨識一列；data 是模型原始結果，寫進去之後不改
    ocr_reviews   一次覆核一列，連到被覆核的那次辨識；只能新增
寫資料庫的 SQL 和稽核紀錄在 evidence_db.py。

原圖還是存成檔案（docs/06 第 6 節：大型檔案存檔案，資料庫只存位置和雜湊），位置是 repo 根目錄的
runtime/evidence/<evidence_id>/original.jpg（組長 10/4；.gitignore 排除）。一個位元組都不改，SHA-256 就是對它算的。
上傳時先存原圖、再寫資料庫；資料庫寫失敗就把原圖刪掉，使用者拿到 evidence_id 時兩邊一定都有（docs/02 第 10 節）。
第 8 步以前只存成 record.json 的舊照片不搬（組長 10/10），原圖照樣留著，只是查不到。

同時有好幾個請求要改同一張照片時（例如兩位主管同時覆核、覆核時剛好重新辨識），
「讀出 → 檢查 → 存」整段要包在 locked() 裡：一個資料庫交易，先鎖案件、再鎖這張照片，後到的人排隊。

關於 EXIF 位置資料（docs/02 第 4.1 節「移除或避免展示」）：
原檔要保留才能稽核、對得上 SHA-256，所以這裡不改原檔；API 回應和頁面都不會帶出 EXIF 內容。
"""

import hashlib
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg

from app.common.auth import Actor
from app.common.errors import ApiError
from app.modules.evidence_ocr import evidence_db
from app.modules.evidence_ocr.access import MODULE

ROOT = Path(__file__).resolve().parents[3]
# 測試時會換成暫存資料夾（monkeypatch），不會寫進真的 runtime/evidence/
EVIDENCE_DIR = ROOT / "runtime" / "evidence"

# 等鎖最多等幾秒；正常一次覆核只要幾毫秒，等這麼久代表有東西卡住
LOCK_TIMEOUT_SECONDS = 10.0


class RecordBusy(Exception):
    """等了 LOCK_TIMEOUT_SECONDS 還拿不到這張照片的鎖。"""


def _now() -> str:
    """
    現在時間（UTC、ISO 8601 格式），存進 created_at。
    精確到微秒：同一秒內連續上傳好幾張，列表才排得出先後。
    """
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _evidence_folder(evidence_id: str) -> Path:
    """某一筆證據的原圖資料夾：runtime/evidence/<evidence_id>/"""
    return EVIDENCE_DIR / evidence_id


@contextmanager
def locked(evidence_id: str) -> Iterator[None]:
    """
    鎖住一張照片：同一時間只有一個請求能「讀出 → 檢查 → 存」這張照片。

        with evidence_store.locked(evidence_id):
            record = evidence_store.load_record(evidence_id)
            ...檢查、決定要存什麼...
            evidence_store.add_review(evidence_id, review, actor)

    整段是一個資料庫交易：先鎖案件（稽核紀錄的雜湊鏈要求），再鎖這張照片；中間丟出錯誤，整段都不算。
    裡面的 load_record、add_review、add_ocr_result 用同一條連線，讀到的就是鎖住時的內容。
    同一個執行緒可以重複進入。找不到這張照片丟 KeyError；等超過 LOCK_TIMEOUT_SECONDS 秒還拿不到，丟 RecordBusy；
    資料庫連不上丟 evidence_db.SaveFailed。
    """
    if evidence_db.held_connection() is not None:
        yield
        return
    if not _looks_like_uuid(evidence_id):
        raise KeyError(evidence_id)
    try:
        with evidence_db.connection() as conn, conn.transaction():
            row = conn.execute("SELECT case_id FROM evidence WHERE evidence_id = %s", (evidence_id,)).fetchone()
            if row is None:
                raise KeyError(evidence_id)
            conn.execute(f"SET LOCAL lock_timeout = '{int(LOCK_TIMEOUT_SECONDS * 1000)}ms'")
            try:
                conn.execute("SELECT 1 FROM cases WHERE case_id = %s FOR UPDATE", (row[0],))
                conn.execute("SELECT 1 FROM evidence WHERE evidence_id = %s FOR UPDATE", (evidence_id,))
            except psycopg.errors.LockNotAvailable:
                raise RecordBusy(evidence_id) from None
            with evidence_db.holding(conn):
                yield
    except (psycopg.Error, RuntimeError) as error:
        raise evidence_db.SaveFailed(str(error)) from error


def record_version(record: dict[str, Any]) -> int:
    """
    這張照片「現在的版本」＝修訂版號（evidence.revision）：每多一次辨識或覆核就加一，只會變大。
    覆核時送 expected_version，跟這個值比對，就知道送出的人看到的是不是最新的內容。
    沒有 revision 的（頁面上 Golden Case 的假資料）用辨識次數＋覆核次數，算法一樣。
    """
    if "revision" in record:
        return record["revision"]
    return len(record.get("ocr_results") or []) + len(record.get("reviews") or [])


def save_upload(case_id: str, data: bytes, *, filename: str | None, content_type: str, extension: str,
                width: int, height: int, actor: Actor, asset_id: str | None = None,
                photo_kind: str = "device", idempotency: tuple[str, str] | None = None) -> dict[str, Any]:
    """
    存一張剛上傳的圖片，建立新的 evidence_id，回傳這筆證據的紀錄（record）。

    參數：
        case_id      這張圖屬於哪個案件
        data         上傳的原始位元組（原封不動存下來）
        filename     使用者電腦上的檔名，只用來顯示
        content_type 依實際檔案格式判斷的類型（image_files.check_image 的結果）
        extension    存檔用的副檔名，例如 ".jpg"
        width/height 圖片寬高（像素）
        actor        上傳的人（登入身分；created_by 和稽核紀錄用）
        asset_id     選填的設備編號；只當關聯資料，不會拿來猜警報碼（docs/02 第 4.1 節）
        photo_kind   "device"（設備畫面，要辨識和覆核）或 "completion"（技師的完工照片，只存檔；組長 10/5 第 7 點）
        idempotency  (Idempotency-Key, 請求指紋)：有帶的話，同一個交易記下這個 key 對應的 evidence_id

    先存原圖，再寫資料庫（evidence 一列＋稽核紀錄）；資料庫寫失敗就刪掉原圖資料夾，錯誤照樣丟出去
    （evidence_db.SaveFailed，或案件剛好被結案的 ApiError）。
    """
    evidence_id = str(uuid4())
    folder = _evidence_folder(evidence_id)
    folder.mkdir(parents=True, exist_ok=False)          # 新的 UUID 不會重複；真的撞到就讓它報錯
    original_path = folder / f"original{extension}"
    record = {
        "evidence_id": evidence_id,
        "case_id": case_id,
        "file_path": original_path.relative_to(ROOT).as_posix() if original_path.is_relative_to(ROOT)
                     else original_path.as_posix(),        # 存相對路徑，換電腦也對得上
        "sha256": hashlib.sha256(data).hexdigest(),
        "content_type": content_type,
        "created_by": actor.actor_id,
        "created_at": _now(),
        # ---- evidence.metadata ----
        "filename": filename,
        "size_bytes": len(data),
        "width": width,
        "height": height,
        "source": "internal_web",                           # docs/02 第 4.1 節：圖片來源只能是 internal_web
        "asset_id": asset_id,
        "photo_kind": photo_kind,
        "revision": 0,
        "ocr_results": [],
        "reviews": [],
    }
    try:
        original_path.write_bytes(data)
        evidence_db.record_upload(record, actor, idempotency)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)       # 沒存成功的照片不留檔案（沒有人拿到這個 evidence_id）
        raise
    return record


def load_record(evidence_id: str) -> dict[str, Any] | None:
    """
    讀一張照片的紀錄（原圖資訊、每次 OCR 結果、每次覆核，舊的在前）；找不到就回 None。
    evidence_id 不是 UUID 格式的，直接當作找不到，不拿去查資料庫。
    """
    if not _looks_like_uuid(evidence_id):
        return None
    with _reading() as conn:
        return _load(conn, evidence_id)


def image_path(record: dict[str, Any]) -> Path:
    """這筆證據的原圖在電腦上的完整路徑。"""
    path = Path(record["file_path"])
    return path if path.is_absolute() else ROOT / path


def list_all_records() -> list[dict[str, Any]]:
    """列出全部證據，依上傳時間排序（舊的在前）。主管的覆核收件匣用；誰看得到哪一筆，由 access.py 另外檢查。"""
    return _list("TRUE")


def list_case_records(case_id: str) -> list[dict[str, Any]]:
    """列出某個案件的所有證據，依上傳時間排序（舊的在前）。"""
    if not _looks_like_uuid(case_id):
        return []
    return _list("case_id = %s", case_id)


def find_same_image(case_id: str, sha256: str) -> list[dict[str, Any]]:
    """
    同一個案件裡，原檔一模一樣（SHA-256 相同）的證據（docs/02 第 10 節：以 case_id + sha256 偵測重複上傳）。
    """
    if not _looks_like_uuid(case_id):
        return []
    return _list("case_id = %s AND sha256 = %s", case_id, sha256)


def add_ocr_result(evidence_id: str, *, actor: Actor, model_version: str, data: dict[str, Any],
                   confidence: float | None, processing_ms: int, warnings: list[str], status: str = "success",
                   details: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    把一次 OCR 的結果接在這筆證據後面（ocr_results 一列、修訂版號加一、稽核紀錄），回傳這次的結果（含 ocr_result_id）。

    舊的結果不覆蓋：同一張圖重跑 OCR（例如換了方法），每次都留下來，
    才能追溯「模型原始結果」（docs/02 第 5.5 節：保留模型原始結果，不得覆蓋到無法追溯）。

    參數 data 是契約第 4.2 節的欄位；confidence、processing_ms、warnings 是 API 回應外框要用的，
    一起存下來，之後查詢（GET）才能原樣回給使用者。
    status 是信封的 status（改良版要重拍、非設備畫面、有欄位沒輸出時是 "needs_review"，docs/02 第 5.3 節）；
    details 是改良版的追溯細節（品質數字、前處理參數、哪些欄位為什麼沒輸出），只存不回傳。
    """
    with locked(evidence_id):
        record = load_record(evidence_id)
        if record is None:
            raise KeyError(evidence_id)
        result = {
            "ocr_result_id": str(uuid4()),
            "evidence_id": evidence_id,
            "case_id": record["case_id"],
            "model_version": model_version,
            "review_status": "unreviewed",
            "data": data,
            "created_at": _now(),
            # ---- 回應外框要用的（存在 ocr_results.data["run"]）----
            "confidence": confidence,
            "processing_ms": processing_ms,
            "warnings": warnings,
            "status": status,
            "details": details or {},
        }
        evidence_db.record_ocr(result, record["sha256"], actor)
        return result


def add_review(evidence_id: str, review: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """
    把一次人工覆核接在這筆證據後面（ocr_reviews 一列、更新那次辨識的 review_status、修訂版號加一、稽核紀錄），
    回傳存下來的那一筆（docs/02 第 5.5 節）。

    只新增、不修改：模型的辨識結果（ocr_results.data）原封不動，每一次覆核（誰、什麼時候、改了什麼、為什麼）
    都留下來，才追溯得到「最後的值是模型讀的，還是人改的」。
    內容由 review.py 組好；存下來的那一筆另外記 version：存完之後的修訂版號。

    「檢查有沒有人先改過 → 存」要在同一個 locked() 裡（router.py 的覆核就是這樣做）；
    這裡自己也會上鎖，單獨呼叫一樣安全。
    """
    with locked(evidence_id):
        record = load_record(evidence_id)
        if record is None:
            raise KeyError(evidence_id)
        saved = {"review_id": str(uuid4()), "evidence_id": evidence_id, "case_id": record["case_id"],
                 **review, "created_at": _now(), "version": record_version(record) + 1}
        evidence_db.record_review(saved, record["sha256"], actor)
        return saved


def photo_kind(record: dict[str, Any]) -> str:
    """設備畫面照片（device）或完工照片（completion）。"""
    return record.get("photo_kind") or "device"


def latest_ocr_result(record: dict[str, Any]) -> dict[str, Any] | None:
    """這筆證據最近一次的 OCR 結果；還沒跑過 OCR 就回 None。"""
    return record["ocr_results"][-1] if record["ocr_results"] else None


# ---------- 讀資料庫 ----------

@contextmanager
def _reading() -> Iterator[psycopg.Connection]:
    """讀取用的連線（在 locked() 裡就用它那一條）。資料庫連不上：503，可以稍後重試。"""
    try:
        with evidence_db.connection() as conn:
            yield conn
    except (psycopg.Error, RuntimeError):
        raise ApiError(503, "EVIDENCE_STORE_UNAVAILABLE", "暫時讀不到照片資料（資料庫連不上），請稍後再試",
                       module=MODULE, retryable=True) from None


def _list(where: str, *params: Any) -> list[dict[str, Any]]:
    with _reading() as conn:
        ids = [row[0] for row in conn.execute(
            f"SELECT evidence_id::text FROM evidence WHERE {where} ORDER BY created_at, evidence_id", params)]
        return [_load(conn, evidence_id) for evidence_id in ids]


def _load(conn: psycopg.Connection, evidence_id: str) -> dict[str, Any] | None:
    """把資料庫的三張表組回一筆紀錄（形狀跟第 8 步以前的 record.json 一樣，router、頁面不用改）。"""
    row = conn.execute("SELECT evidence_id::text, case_id::text, file_path, sha256, content_type, created_by, "
                       "created_at, metadata, revision FROM evidence WHERE evidence_id = %s",
                       (evidence_id,)).fetchone()
    if row is None:
        return None
    evidence_id, case_id, file_path, sha256, content_type, created_by, created_at, metadata, revision = row
    ocr_results = []
    model_versions = {}
    for ocr_result_id, model_version, review_status, data, ocr_created_at in conn.execute(
            "SELECT ocr_result_id::text, model_version, review_status, data, created_at FROM ocr_results "
            "WHERE evidence_id = %s ORDER BY created_at, ocr_result_id", (evidence_id,)):
        run = data.pop("run", {})
        model_versions[ocr_result_id] = model_version
        ocr_results.append({"ocr_result_id": ocr_result_id, "evidence_id": evidence_id, "case_id": case_id,
                            "model_version": model_version, "review_status": review_status, "data": data,
                            "created_at": _iso(ocr_created_at), **run})
    reviews = []
    for (review_id, ocr_result_id, decision, review_status, reviewed_result, reason, reviewer_id, role, version,
         request_id, data, review_created_at) in conn.execute(
            "SELECT review_id::text, ocr_result_id::text, decision, review_status, reviewed_result, reason, "
            "reviewer_id, role, revision, request_id, data, created_at FROM ocr_reviews "
            "WHERE evidence_id = %s ORDER BY revision", (evidence_id,)):
        reviews.append({"review_id": review_id, "evidence_id": evidence_id, "case_id": case_id,
                        "ocr_result_id": ocr_result_id, "model_version": model_versions.get(ocr_result_id),
                        "decision": decision, "review_status": review_status, "reviewed_result": reviewed_result,
                        "reason": reason, "action": f"evidence_review_{decision}", "reviewer_id": reviewer_id,
                        "role": role, "request_id": request_id, **data, "created_at": _iso(review_created_at),
                        "version": version})
    return {"evidence_id": evidence_id, "case_id": case_id, "file_path": file_path, "sha256": sha256,
            "content_type": content_type, "created_by": created_by, "created_at": _iso(created_at),
            **metadata, "revision": revision, "ocr_results": ocr_results, "reviews": reviews}


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _looks_like_uuid(value: str) -> bool:
    """是不是 8-4-4-4-12 的 UUID 格式（只允許十六進位數字和連字號）。"""
    parts = value.split("-")
    return ([len(part) for part in parts] == [8, 4, 4, 4, 12]
            and all(char in "0123456789abcdef" for char in value.replace("-", "").lower()))
