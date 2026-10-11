"""
M2 寫進共用資料庫（第 8 步第一階段，組長 10/10；docs/06 第 3、6 節，docs/02 第 5.5、10 節）。

在整體流程中的位置：

    router.py → evidence_store.py（存原圖、讀資料、locked() 鎖住一張照片）
                   └─ 【這個檔案：寫資料庫＋稽核紀錄】

M3、M4、M5 引用照片時去共用的 evidence 表查（case_id + evidence_id），查不到就 404；所以：
  - 上傳：evidence 一列（metadata 放檔名、大小、寬高等；revision 從 0 開始）；有帶 Idempotency-Key 的一起記下
  - 辨識：ocr_results 一列。data 是模型原始結果（契約 4.2 欄位放最上層，回應外框用的放 data["run"]），之後不改；
          revision 加一
  - 覆核：ocr_reviews 一列（migration 008，組長 10/10），更新那次辨識的 review_status，revision 加一
後續模組讀 evidence_current（migration 008 的 view）：有效值、原始值、覆核來源、要不要警示。
在 evidence_store.locked() 裡呼叫時，用它那一條連線（同一個交易，變成交易裡的 savepoint）。
每一步都寫一筆稽核紀錄（module=evidence_ocr），跟資料在同一個交易：要嘛都成功，要嘛都不算。
寫之前先鎖住案件（稽核雜湊鏈要求），再確認案件沒有結束（檢查權限之後、寫入之前剛好被結案也擋得到）。

資料庫連不上或寫失敗，丟 SaveFailed（router 回 503、可以重試）；整個交易復原，上傳的原圖也會被刪掉。
"""

import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from app.common import audit, db
from app.common.auth import Actor
from app.common.errors import ApiError
from app.modules.evidence_ocr.access import CLOSED_STATES, MODULE

UPLOAD_ACTION = "evidence_upload"
OCR_ACTION = "evidence_ocr"


class SaveFailed(Exception):
    """資料庫連不上或寫入失敗；什麼都沒寫進去，可以重試。"""


# evidence_store.locked() 拿到的連線（同一個執行緒裡，讀和寫都用它，才會在同一個交易）
_held = threading.local()


def held_connection() -> psycopg.Connection | None:
    return getattr(_held, "conn", None)


@contextmanager
def holding(conn: psycopg.Connection) -> Iterator[None]:
    """這段時間裡，這個執行緒的讀寫都用 conn。"""
    _held.conn = conn
    try:
        yield
    finally:
        _held.conn = None


@contextmanager
def connection() -> Iterator[psycopg.Connection]:
    """在 locked() 裡就用它那一條連線（同一個交易）；外面就開一條新的。"""
    conn = held_connection()
    if conn is not None:
        yield conn
        return
    with db.connect() as conn:
        yield conn


METADATA_KEYS = ("filename", "size_bytes", "width", "height", "source", "asset_id", "photo_kind")


def find_upload_repeat(actor: Actor, idempotency_key: str, fingerprint: str) -> str | None:
    """
    上傳的重送（docs/06 第 5.1 節）：同一個人用同一個 Idempotency-Key 上傳過，回傳那一筆的 evidence_id；
    同一個 key 換了內容回 409；沒用過回 None。存檔前先問，重送就不會多存一份原圖。
    """
    try:
        with connection() as conn:
            saved = conn.execute("SELECT fingerprint, response FROM idempotency_keys "
                                 "WHERE actor_id = %s AND idempotency_key = %s",
                                 (actor.actor_id, idempotency_key)).fetchone()
    except (psycopg.Error, RuntimeError) as error:
        raise SaveFailed(str(error)) from error
    if saved is None:
        return None
    if saved[0] != fingerprint:
        raise ApiError(409, "IDEMPOTENCY_KEY_REUSED", "這個 Idempotency-Key 已經用在不同的上傳", module=MODULE)
    return saved[1]["evidence_id"]


def record_upload(record: dict[str, Any], actor: Actor,
                  idempotency: tuple[str, str] | None = None) -> None:
    """
    上傳：evidence 一列（metadata 放檔名、大小、寬高等；revision 從 0 開始）＋稽核紀錄。
    idempotency 是 (Idempotency-Key, 請求指紋)：同一個交易記下這個 key 對應的 evidence_id。
    兩個同 key 的請求同時到，後到的寫 key 會撞到主鍵 → SaveFailed（503），重送時就會拿到第一筆。
    """
    def write(conn: psycopg.Connection) -> None:
        metadata = {key: record.get(key) for key in METADATA_KEYS}
        conn.execute("INSERT INTO evidence (evidence_id, case_id, file_path, sha256, content_type, created_by, "
                     "created_at, metadata) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                     (record["evidence_id"], record["case_id"], record["file_path"], record["sha256"],
                      record["content_type"], record["created_by"], record["created_at"], Jsonb(metadata)))
        if idempotency is not None:
            conn.execute("INSERT INTO idempotency_keys (actor_id, idempotency_key, fingerprint, status_code, response) "
                         "VALUES (%s, %s, %s, 201, %s)",
                         (actor.actor_id, idempotency[0], idempotency[1],
                          Jsonb({"evidence_id": record["evidence_id"]})))
        after = {"evidence_id": record["evidence_id"], "sha256": record["sha256"],
                 "photo_kind": record.get("photo_kind", "device")}
        _audit(conn, record["case_id"], UPLOAD_ACTION, actor, None, after, str(uuid4()),
               evidence_versions=[record["sha256"]])

    _in_transaction(record["case_id"], "上傳照片", write)


def record_ocr(result: dict[str, Any], sha256: str, actor: Actor) -> None:
    """辨識：ocr_results 一列（模型原始結果）＋稽核紀錄。"""
    data = {**result["data"], "run": {key: result.get(key) for key in
                                      ("confidence", "processing_ms", "warnings", "status", "details")}}

    def write(conn: psycopg.Connection) -> None:
        conn.execute("INSERT INTO ocr_results (ocr_result_id, evidence_id, case_id, model_version, review_status, "
                     "data, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                     (result["ocr_result_id"], result["evidence_id"], result["case_id"], result["model_version"],
                      result["review_status"], Jsonb(_finite(data)), result["created_at"]))
        _bump_revision(conn, result["evidence_id"])
        after = {"evidence_id": result["evidence_id"], "ocr_result_id": result["ocr_result_id"],
                 "quality_status": result["data"].get("quality_status"), "review_status": result["review_status"]}
        _audit(conn, result["case_id"], OCR_ACTION, actor, None, after, str(uuid4()),
               evidence_versions=[sha256], model_version=result["model_version"])

    _in_transaction(result["case_id"], "重新辨識", write)


REVIEW_DETAIL_KEYS = ("corrections", "model_result", "quality_status", "before", "after", "idempotency_key",
                      "request_fingerprint")


def record_review(saved: dict[str, Any], sha256: str, actor: Actor) -> None:
    """
    覆核：ocr_reviews 一列（連到被覆核的那次 OCR）、更新那次辨識的 review_status（只改這一格，模型結果 data 不動）、
    修訂版號加一、稽核紀錄，全部同一個交易（組長 10/10）。
    """
    def write(conn: psycopg.Connection) -> None:
        revision = _bump_revision(conn, saved["evidence_id"])
        conn.execute("INSERT INTO ocr_reviews (review_id, ocr_result_id, evidence_id, case_id, decision, review_status, "
                     "reviewed_result, reason, reviewer_id, role, revision, request_id, data, created_at) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                     (saved["review_id"], saved["ocr_result_id"], saved["evidence_id"], saved["case_id"],
                      saved["decision"], saved["review_status"],
                      Jsonb(saved["reviewed_result"]) if saved["reviewed_result"] is not None else None,
                      saved["reason"], saved["reviewer_id"], saved["role"], revision, saved["request_id"],
                      Jsonb(_finite({key: saved.get(key) for key in REVIEW_DETAIL_KEYS})), saved["created_at"]))
        conn.execute("UPDATE ocr_results SET review_status = %s WHERE ocr_result_id = %s",
                     (saved["review_status"], saved["ocr_result_id"]))
        _audit(conn, saved["case_id"], saved["action"], actor, saved["before"], saved["after"], saved["request_id"],
               evidence_versions=[sha256], model_version=saved["model_version"],
               evidence_id=saved["evidence_id"], ocr_result_id=saved["ocr_result_id"],
               review_status=saved["review_status"], reason=saved["reason"])

    _in_transaction(saved["case_id"], "覆核或更正", write)


def _in_transaction(case_id: str, action: str, write) -> None:
    """鎖住案件 → 確認沒結束 → 寫入；全部在同一個交易。資料庫的錯誤一律變成 SaveFailed。"""
    try:
        with connection() as conn, conn.transaction():
            row = conn.execute("SELECT state FROM cases WHERE case_id = %s FOR UPDATE", (case_id,)).fetchone()
            if row is None:                             # 權限檢查時還在，寫入前不見了（正常不會發生）
                raise ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=MODULE)
            if row[0] in CLOSED_STATES:
                raise ApiError(409, "CASE_CLOSED", f"這個案件已經結束，不能再{action}；如果設備又有問題，請重新報修",
                               module=MODULE)
            write(conn)
    except (psycopg.Error, RuntimeError) as error:
        raise SaveFailed(str(error)) from error


def _bump_revision(conn: psycopg.Connection, evidence_id: str) -> int:
    """修訂版號加一，回傳新的版號（每次重新辨識或覆核）。"""
    row = conn.execute("UPDATE evidence SET revision = revision + 1 WHERE evidence_id = %s RETURNING revision",
                       (evidence_id,)).fetchone()
    if row is None:                                 # 第 8 步以前上傳、資料庫沒有的舊照片
        raise ApiError(409, "EVIDENCE_NOT_IN_DATABASE", "這張照片是舊版存的，沒有資料庫紀錄；請重新上傳",
                       module=MODULE)
    return row[0]


def _audit(conn: psycopg.Connection, case_id: str, action: str, actor: Actor, before: Any, after: Any,
           request_id: str, **extra: Any) -> None:
    event = audit.new_event(case_id, action, actor, _finite(before), _finite(after), request_id,
                            **{key: _finite(value) for key, value in extra.items()})
    audit.append(conn, MODULE, event)


def _finite(value: Any) -> Any:
    """資料庫的 JSON 不收 NaN、無限大：換成 None（改良版的品質數字可能算不出來）。"""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(item) for item in value]
    return value
