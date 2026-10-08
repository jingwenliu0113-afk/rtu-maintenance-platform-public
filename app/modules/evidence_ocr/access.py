"""
M2 的權限：誰可以上傳、辨識、覆核、查看哪一張照片（docs/06 第 3 節；組長 10/5 第 5～7 點）。

在整體流程中的位置：

    router.py（API）、pages.py（頁面） → 【這個檔案：先檢查權限】 → 再做事

兩層檢查，兩層都要過：
  1. 案件：這個人能不能存取這個案件。一律問共用的 cases.get_case_view（組長第 5 點），規則是
       主管、稽核：全部案件；報修者：自己報修的案件；技師：工單指派給自己的案件；Demo 管理：不能看。
     看不到的案件回 404，跟不存在一樣，不透露案件存不存在（get_case_view 也會在稽核紀錄留一筆）。
  2. M2 的動作：上傳、辨識、覆核、查看的權限分開（組長第 7 點：不能把技師加進同一組就全部開放）

          動作    報修者              主管    技師                稽核
          上傳    ✓                   ✓       ✓（只存檔，完工照片）
          辨識    自己上傳的          ✓
          覆核    自己上傳的          ✓
          查看    ✓                   ✓       ✓                   ✓

     「自己上傳的」看存檔裡的 created_by（組長第 6 點：第 4 步就能檢查，不用等資料庫）。

已結案、已拒絕的案件不能再上傳照片，也不能重新辨識、覆核或更正（docs/06 第 4 節：終止狀態，不得竄改歷史案件；
組長 10/8 確認）。照片和以前的辨識、覆核紀錄照樣看得到（稽核要用），只是不能再改。要改哪些狀態算結束，改 CLOSED_STATES。
"""

from typing import Any

import psycopg

from app.common import cases
from app.common.auth import Actor
from app.common.errors import ApiError

MODULE = "evidence_ocr"

UPLOAD_ROLES = frozenset({"reporter", "supervisor", "technician"})
OCR_ROLES = frozenset({"reporter", "supervisor"})
REVIEW_ROLES = frozenset({"reporter", "supervisor"})
READ_ROLES = frozenset({"reporter", "supervisor", "technician", "auditor"})

# 技師上傳的是完工照片（組長第 7 點）：只存檔、不自動辨識、不進覆核收件匣，給 M5 的完工附件引用
COMPLETION_UPLOADER_ROLES = frozenset({"technician"})

# 案件已經結束，不能再加照片（暫定，等組長回覆）
CLOSED_STATES = frozenset({"CLOSED", "REJECTED"})


def lookup_case(case_id: str, actor: Actor) -> dict[str, Any]:
    """
    問共用的 cases.get_case_view：這個人看得到這個案件嗎？看得到就回傳案件資料（"case" 那一段）。

    回傳的欄位依角色不同：報修者只有 case_id、state、created_at、updated_at（非敏感狀態）；
    主管、稽核、技師另外有 case_code、site_code、reporter_id 等。
    看不到、不存在：404 CASE_NOT_FOUND；角色不能看案件：403。
    資料庫連不上：503，可以稍後重試（不會讓整個頁面壞掉）。
    """
    try:
        return cases.get_case_view(case_id, actor)["case"]
    except ApiError as error:
        raise ApiError(error.status_code, error.code, error.message, module=MODULE) from None
    except (psycopg.Error, RuntimeError):
        raise ApiError(503, "CASE_LOOKUP_UNAVAILABLE", "暫時無法確認案件資料（資料庫連不上），請稍後再試",
                       module=MODULE, retryable=True) from None


def _forbidden(action: str) -> ApiError:
    return ApiError(403, "FORBIDDEN", f"這個角色不能{action}", module=MODULE)


def check_upload(case_id: str, actor: Actor) -> dict[str, Any]:
    """上傳前的檢查（組長第 5 點：上傳前就檢查案件）。通過就回傳案件資料。"""
    if actor.role not in UPLOAD_ROLES:
        raise _forbidden("上傳照片")
    case = lookup_case(case_id, actor)
    _ensure_case_open(case, "上傳照片")
    return case


def check_read(record: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """查看一張照片（API 查詢、明細頁、原圖預覽都用這個）。通過就回傳案件資料。"""
    if actor.role not in READ_ROLES:
        raise _forbidden("查看照片")
    return lookup_case(record["case_id"], actor)


def check_ocr(record: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """執行辨識：主管可以；報修者只能辨識自己上傳的照片。"""
    if actor.role not in OCR_ROLES:
        raise _forbidden("執行照片辨識")
    case = lookup_case(record["case_id"], actor)
    _ensure_own_upload(record, actor, "辨識")
    _ensure_case_open(case, "重新辨識")
    return case


def check_review(record: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """
    人工覆核（組長第 6 點）：報修者要同時符合「目前仍能存取該案件」及「圖片是自己上傳」；
    主管要能存取該案件。
    """
    if actor.role not in REVIEW_ROLES:
        raise _forbidden("覆核照片辨識結果")
    case = lookup_case(record["case_id"], actor)
    _ensure_own_upload(record, actor, "覆核")
    _ensure_case_open(case, "覆核或更正")
    return case


def can_review(record: dict[str, Any], actor: Actor | None) -> bool:
    """頁面用：要不要顯示覆核按鈕（案件權限另外在進頁面時就檢查過了）。真正的檢查還是在 API。"""
    if actor is None or actor.role not in REVIEW_ROLES:
        return False
    return actor.role != "reporter" or record.get("created_by") == actor.actor_id


def _ensure_case_open(case: dict[str, Any], action: str) -> None:
    """已結案、已拒絕的案件（CLOSED_STATES）不能再改：回 409 CASE_CLOSED。"""
    if case.get("state") in CLOSED_STATES:
        raise ApiError(409, "CASE_CLOSED", f"這個案件已經結束，不能再{action}；如果設備又有問題，請重新報修",
                       module=MODULE)


def _ensure_own_upload(record: dict[str, Any], actor: Actor, action: str) -> None:
    if actor.role == "reporter" and record.get("created_by") != actor.actor_id:
        raise ApiError(403, "NOT_UPLOADER", f"報修者只能{action}自己上傳的照片", module=MODULE)


def photo_kind_for(actor: Actor) -> str:
    """上傳的人是技師 → 完工照片（completion）；其他 → 設備畫面照片（device）。"""
    return "completion" if actor.role in COMPLETION_UPLOADER_ROLES else "device"
