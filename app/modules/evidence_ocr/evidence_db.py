"""
M2 寫進共用資料庫（第 8 步第一階段，組長 10/10；docs/06 第 3、6 節，docs/02 第 5.5、10 節）。

在整體流程中的位置：

    router.py → evidence_store.py（存原圖、record.json）
                   └─ 寫 record.json 之前呼叫 on_save → 【這個檔案：寫資料庫＋稽核紀錄】

M3、M4、M5 引用照片時去共用的 evidence 表查（case_id + evidence_id），查不到就 404；所以：
  - 上傳：evidence 一列（表上有的 7 個欄位）
  - 辨識：ocr_results 一列。data 是模型原始結果（契約 4.2 欄位放最上層，回應外框用的放 data["run"]），之後不改
  - 覆核：只更新那一次辨識的 review_status；覆核內容第一階段還在 record.json（要不要新表等組長決定）
每一步都寫一筆稽核紀錄（module=evidence_ocr），跟資料在同一個交易：要嘛都成功，要嘛都不算。
寫之前先鎖住案件（稽核雜湊鏈要求），再確認案件沒有結束（檢查權限之後、寫入之前剛好被結案也擋得到）。

資料庫連不上或寫失敗，丟 SaveFailed（router 回 503、可以重試）；這時 evidence_store 不會寫 record.json。
"""

import math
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


def record_upload(record: dict[str, Any], actor: Actor) -> None:
    """上傳：evidence 一列＋稽核紀錄。"""
    def write(conn: psycopg.Connection) -> None:
        conn.execute("INSERT INTO evidence (evidence_id, case_id, file_path, sha256, content_type, created_by, "
                     "created_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                     (record["evidence_id"], record["case_id"], record["file_path"], record["sha256"],
                      record["content_type"], record["created_by"], record["created_at"]))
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
        after = {"evidence_id": result["evidence_id"], "ocr_result_id": result["ocr_result_id"],
                 "quality_status": result["data"].get("quality_status"), "review_status": result["review_status"]}
        _audit(conn, result["case_id"], OCR_ACTION, actor, None, after, str(uuid4()),
               evidence_versions=[sha256], model_version=result["model_version"])

    _in_transaction(result["case_id"], "重新辨識", write)


def record_review(saved: dict[str, Any], sha256: str, actor: Actor) -> None:
    """覆核：更新那一次辨識的 review_status（只改這一格，模型結果 data 不動）＋稽核紀錄。"""
    def write(conn: psycopg.Connection) -> None:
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
        with db.connect() as conn, conn.transaction():
            row = conn.execute("SELECT state FROM cases WHERE case_id = %s FOR UPDATE", (case_id,)).fetchone()
            if row is None:                             # 權限檢查時還在，寫入前不見了（正常不會發生）
                raise ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=MODULE)
            if row[0] in CLOSED_STATES:
                raise ApiError(409, "CASE_CLOSED", f"這個案件已經結束，不能再{action}；如果設備又有問題，請重新報修",
                               module=MODULE)
            write(conn)
    except (psycopg.Error, RuntimeError) as error:
        raise SaveFailed(str(error)) from error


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
