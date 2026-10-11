"""
M2 設備畫面與警報碼 OCR — 展示頁面（docs/02 第 8 節：圖片上傳頁、OCR 覆核頁、評估頁）

寫法照 app/modules/fault_analysis/pages.py 的範本：頁面跟 API 分開，網址 /demo 開頭、回 HTML、
不出現在 API 文件裡（include_in_schema=False），用 {% extends "base.html" %} 套共用版型。
寫好之後把網址交給組長，由組長接進 app/main.py 和共用導覽（組長 10/5 第 8 點）。

    /demo/evidence                         照片清單：依角色列出看得到的照片（技師、稽核的入口）
    /demo/evidence/upload?case_id=…        M2 圖片上傳：報修者、主管上傳設備照片（上傳完自動辨識）；技師上傳完工照片
    /demo/evidence/review                  M2 OCR 覆核：主管的收件匣（只有清單；點一張進覆核頁）
    /demo/evidence/guide                   覆核怎麼判斷：給要覆核的人看的說明
    /demo/evidence/evaluation              評估結果：baseline 與改良版的分數、品質拒絕矩陣、版本、失敗案例（主管、稽核）
    /demo/evidence/evaluation/{split}/{image_id}/image
                                           評估頁失敗案例的原圖（只開放 development、validation 認錯的照片）
    /demo/evidence/{evidence_id}           一張照片：覆核、修改紀錄、詳細資料分成三個分頁；依角色顯示
    /demo/evidence/{evidence_id}/image     原圖預覽：依 EXIF 轉正後重新編碼，不帶 EXIF（組長 10/5 第 3 點）

畫面的原則：
  - 每一頁只做一件事；M2 的頁面左邊都有同一份選單（_layout.html）
  - 選單只列出「現在這個帳號能用的」；帳號換了、這頁不能用，就直接帶到他能用的頁面，不顯示「請切換帳號」

分工（組長 10/5 第 4 點）：
  - 讀資料：這裡直接呼叫共用的案件查詢與授權（access.py → cases.get_case_view）和 M2 的證據存放，不另外做 API
  - 改資料：上傳、辨識、覆核一律由畫面上的 JavaScript 呼叫 router.py 的 API，權限由 API 再檢查一次
整理畫面要顯示的內容在 views.py；這個檔案只負責「誰能看哪一頁」和「把資料交給範本」。
"""

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import cv2
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app import web
from app.common import cases
from app.common.auth import Actor
from app.common.errors import ApiError
from app.modules.evidence_ocr import access, evaluation_view, evidence_store, router, views
from app.modules.evidence_ocr.image_files import decode_image
from app.modules.evidence_ocr.parsing import READING_NAMES, READING_UNITS

pages = APIRouter(tags=["M2 設備畫面與警報碼 OCR（頁面）"])
templates = web.templates_for(Path(__file__).parent / "templates")
templates.env.filters["unit_label"] = lambda unit: views.UNIT_LABELS.get(unit, unit or "")

LIST_PAGE = "/demo/evidence"
UPLOAD_PAGE = "/demo/evidence/upload"
REVIEW_PAGE = "/demo/evidence/review"
GUIDE_PAGE = "/demo/evidence/guide"
EVALUATION_PAGE = "/demo/evidence/evaluation"

# 評估頁給誰看（使用者 10/11 決定）：主管看整體品質、稽核查核；報修者、技師用不到分數，失敗案例又會露出照片
EVALUATION_ROLES = frozenset({"supervisor", "auditor"})

# Golden Case 假資料那一筆的原圖（router.py 的假資料就是照這張圖做的）
MOCK_IMAGE = Path(__file__).resolve().parents[3] / "fixtures" / "golden_case_001" / "inputs" / router.MOCK_FILENAME

# 縮圖的長邊（清單用；照片頁用原尺寸，框的座標才對得上）
THUMBNAIL_LONG_SIDE = 320


# ---------------------------------------------------------------------------
# 左邊的選單：只列出這個帳號能用的
# ---------------------------------------------------------------------------

# (代號, 分組, 名稱, 網址, 誰能用)
MENU = [
    ("review", "工作", "覆核收件匣", REVIEW_PAGE, {"supervisor"}),
    ("upload", "工作", "上傳照片", UPLOAD_PAGE, access.UPLOAD_ROLES),
    ("list", "工作", "照片清單", LIST_PAGE, access.READ_ROLES),
    ("guide", "說明", "覆核怎麼判斷", GUIDE_PAGE, access.REVIEW_ROLES),
    ("evaluation", "說明", "評估結果", EVALUATION_PAGE, EVALUATION_ROLES),
]

# 帳號換了、這頁不能用時，帶到這個角色的第一頁
HOME_BY_ROLE = {"supervisor": REVIEW_PAGE, "reporter": LIST_PAGE, "technician": LIST_PAGE, "auditor": LIST_PAGE}


def can_open(actor: Actor | None, key: str) -> bool:
    """這個帳號能不能用選單上的這一項。"""
    return actor is not None and any(item[0] == key and actor.role in item[4] for item in MENU)


def menu_for(actor: Actor, active: str) -> list[dict[str, Any]]:
    """
    左邊選單：依分組列出這個帳號能用的項目（不能用的不顯示）。
    覆核收件匣旁邊顯示待覆核的張數；技師的「上傳照片」叫「上傳完工照片」。
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for key, group, label, url, roles in MENU:
        if actor.role not in roles:
            continue
        if key == "upload" and actor.role in access.COMPLETION_UPLOADER_ROLES:
            label = "上傳完工照片"
        badge = _pending_count(actor) if key == "review" else None
        groups.setdefault(group, []).append({"key": key, "label": label, "url": url, "active": key == active,
                                             "badge": badge})
    return [{"name": name, "links": links} for name, links in groups.items()]


def _pending_count(actor: Actor) -> int | None:
    """
    主管看得到的待覆核張數（選單上的數字）。要查照片資料庫；連不上就不顯示張數（回 None），
    頁面照樣打得開：不需要照片資料的頁面（例如評估頁）不能因為選單的數字整頁壞掉（組長 10/11 審 #85 第 2 點）。
    """
    try:
        return sum(1 for row in _visible_rows(actor)[0] if row["group"] == "pending")
    except Exception:                                   # 資料庫連不上（503）或其他讀取錯誤：只是少一個數字
        return None


def _page(request: Request, template: str, actor: Actor, active: str, context: dict[str, Any],
          status_code: int = 200) -> HTMLResponse:
    """M2 的每一頁都用這個：加上左邊選單、「從別頁被帶過來」的說明，再交給範本。"""
    moved = request.query_params.get("moved")
    return templates.TemplateResponse(request, template, {
        **context, "menu": menu_for(actor, active), "active": active, "role": actor.role,
        "moved_from": dict((item[0], item[2]) for item in MENU).get(moved) if moved else None,
    }, status_code=status_code)


def _go_home(request: Request, actor: Actor | None, away_from: str) -> Response:
    """
    這個帳號不能用這一頁：帶到他能用的第一頁（頁面上會說明為什麼被帶過來）。
    沒登入、或這個帳號完全沒有 M2 的功能（Demo 管理），才顯示共用的「請切換帳號」。
    """
    home = HOME_BY_ROLE.get(actor.role) if actor else None
    if home is None:
        return web.role_required(request, actor, "報修者、主管、技師或稽核")
    return RedirectResponse(f"{home}?moved={away_from}", status_code=303)


# ---------------------------------------------------------------------------
# 照片清單
# ---------------------------------------------------------------------------

LIST_TABS = [
    ("all", "全部"),
    ("pending", "待覆核"),
    ("usable", "已確認"),
    ("rejected", "重拍或駁回"),
    ("completion", "完工照片"),
]


@pages.get(LIST_PAGE, response_class=HTMLResponse, include_in_schema=False)
def photo_list(request: Request, tab: str = "all", case_id: str | None = None) -> Response:
    """
    照片清單：這個帳號看得到的每一張照片（報修者：自己報修的案件；技師：指派給自己的案件；主管、稽核：全部）。
    所有照片一次送到頁面，分頁籤和案件篩選在畫面上直接切換、不重新載入（畫面才不會跳）；
    網址的 tab、case_id 只決定一打開時停在哪裡。選了案件而且能上傳時，右上角出現「上傳照片到這個案件」。
    """
    actor = web.page_actor(request)
    if not can_open(actor, "list"):
        return _go_home(request, actor, "list")

    rows, lookup_error = _visible_rows(actor, include_completion=True)
    rows.reverse()                                      # 新的在前
    for row in rows:
        row["groups"] = " ".join(key for key, _ in LIST_TABS if _in_tab(row, key))
    return _page(request, "evidence_ocr/list.html", actor, "list", {
        "rows": rows, "tabs": LIST_TABS, "tab": tab, "case_id": case_id or "",
        "counts": {key: sum(1 for row in rows if _in_tab(row, key)) for key, _ in LIST_TABS},
        "case_options": sorted({(row["case_id"], row["case_label"]) for row in rows}, key=lambda item: item[1]),
        "lookup_error": lookup_error,
        "can_upload": actor.role in access.UPLOAD_ROLES,
    })


def _in_tab(row: dict[str, Any], tab: str) -> bool:
    """照片清單的分頁籤：這一列屬不屬於這個分頁。"""
    if tab == "completion":
        return row["kind"] == "completion"
    if row["kind"] == "completion":
        return tab == "all"
    return {"all": True, "pending": row["group"] == "pending", "usable": row["is_usable"],
            "rejected": row["status"] == "rejected"}.get(tab, True)


def _visible_rows(actor: Actor, include_completion: bool = False) -> tuple[list[dict[str, Any]], str | None]:
    """
    這個帳號看得到的照片，每張整理成清單的一列（舊的在前）。
    案件權限一律問共用的 get_case_view（同一個案件只問一次）；資料庫連不上時回傳說明。
    """
    now = datetime.now(timezone.utc)
    rows, lookup_error, case_cache = [], None, {}
    for record in evidence_store.list_all_records():
        if not include_completion and evidence_store.photo_kind(record) != "device":
            continue
        case = _cached_case(record["case_id"], actor, case_cache)
        if isinstance(case, ApiError):
            if case.status_code == 503:
                lookup_error = case.message
            continue
        rows.append(views.inbox_row(views.evidence_view(record, now=now), case))
    return rows, lookup_error


def _cached_case(case_id: str, actor: Actor, cache: dict[str, Any]) -> dict[str, Any] | ApiError:
    """同一個案件只問一次案件權限（清單裡同一個案件常常有好幾張照片）。看不到就記下錯誤。"""
    if case_id not in cache:
        try:
            cache[case_id] = access.lookup_case(case_id, actor)
        except ApiError as error:
            cache[case_id] = error
    return cache[case_id]


# ---------------------------------------------------------------------------
# M2 圖片上傳
# ---------------------------------------------------------------------------

@pages.get(UPLOAD_PAGE, response_class=HTMLResponse, include_in_schema=False)
def upload_page(request: Request, case_id: str | None = None) -> Response:
    """
    上傳頁。一定要從案件進來（網址帶 case_id；防呆 U1：案號不能手打）：
    從 M1、LINE 的連結，或照片清單選一個案件後按「上傳照片到這個案件」。
    進頁面就先檢查案件（組長 10/5 第 5 點）：不存在、沒權限、已結束，各自說明原因和下一步。
    技師進來是「上傳完工照片」：只存檔、不辨識（組長 10/5 第 7 點）。
    """
    actor = web.page_actor(request)
    if not can_open(actor, "upload"):
        return _go_home(request, actor, "upload")

    context: dict[str, Any] = {
        "case_id": case_id,
        "completion_mode": actor.role in access.COMPLETION_UPLOADER_ROLES,
        "limits": {"max_mb": router.MAX_IMAGE_BYTES // (1024 * 1024), "min_side": 200},
        # 拍攝要點、要重拍時的四個動作（docs/02 第 10 節）；同一份，拍照前和重拍時看到的說法一樣
        "recapture_steps": views.RECAPTURE_STEPS,
    }
    if not case_id:
        rows, _ = _visible_rows(actor, include_completion=True)
        context["my_cases"] = sorted({(row["case_id"], row["case_label"]) for row in rows}, key=lambda item: item[1])
        context["recent_cases"], context["recent_error"] = _recent_cases(actor)
        return _page(request, "evidence_ocr/upload.html", actor, "upload", context)

    try:
        case = access.check_upload(case_id, actor)
    except ApiError as error:
        context["case_error"] = {"code": error.code, "message": error.message}
        return _page(request, "evidence_ocr/upload.html", actor, "upload", context, status_code=error.status_code)

    photos = [views.evidence_view(record) for record in evidence_store.list_case_records(case_id)]
    context.update({
        "case": case,
        "photo_count": len(photos),
        "page_config": {
            "caseId": case_id,
            "completionMode": context["completion_mode"],
            "uploadUrl": f"/api/v1/cases/{case_id}/evidence/images",
            "ocrUrl": "/api/v1/evidence/{id}/ocr",
            "detailUrl": "/demo/evidence/{id}",
            "maxBytes": router.MAX_IMAGE_BYTES,
            "minSide": 200,
            "allowedTypes": sorted(router.ALLOWED_CONTENT_TYPES),
            # 這個案件已經有的照片：選好照片時先比對，一樣的話讓使用者選擇沿用或重新上傳（docs/02 第 10 節）
            "existing": [{"sha256": p["record"]["sha256"], "evidenceId": p["evidence_id"]} for p in photos],
            "actorName": actor.display_name,
            # 要重拍、但照片的問題對不到任何一個動作時，標出這幾個（views.RECAPTURE_STEPS_WHEN_UNCLEAR）
            "recaptureWhenUnclear": list(views.RECAPTURE_STEPS_WHEN_UNCLEAR),
        },
    })
    return _page(request, "evidence_ocr/upload.html", actor, "upload", context)


def _recent_cases(actor: Actor) -> tuple[list[dict[str, Any]], str | None]:
    """
    沒帶案號時，給主管列出最近的案件（共用的 cases.list_recent 只給看得到全部案件的人用）。
    報修者、技師沒有共用的「我的案件」查詢，改列出他已經有照片的案件（待組長決定）。
    """
    if actor.role != "supervisor":
        return [], None
    try:
        return cases.list_recent(), None
    except Exception:                                   # 資料庫連不上：頁面照樣打得開，說明原因
        return [], "暫時無法讀取最近的案件（資料庫連不上），請從照片清單選案件"


# ---------------------------------------------------------------------------
# M2 OCR 覆核（主管的收件匣）
# ---------------------------------------------------------------------------

INBOX_TABS = [("pending", "待覆核"), ("recapture", "需重拍"), ("done", "已完成")]


@pages.get(REVIEW_PAGE, response_class=HTMLResponse, include_in_schema=False)
def review_inbox(request: Request, tab: str = "pending", case_id: str | None = None,
                 uploader: str | None = None) -> Response:
    """
    主管的覆核收件匣：上面三張數字卡（待覆核、需重拍、已完成）就是分頁按鈕，下面是清單，可以依案件、上傳者篩選。
    所有照片一次送到頁面，切換分頁和篩選在畫面上直接做、不重新載入（畫面才不會跳）；
    網址的 tab、case_id、uploader 只決定一打開時停在哪裡。點一列進到那一張的覆核頁
    （有上一張／下一張，送出後自動到下一張；防呆 Q1）。
    只列出設備畫面照片（完工照片不用辨識，不列入；防呆 Q3），而且只列主管能存取的案件（組長 10/5 第 4 點）。
    """
    actor = web.page_actor(request)
    if not can_open(actor, "review"):
        return _go_home(request, actor, "review")

    rows, lookup_error = _visible_rows(actor)
    groups = {key: [row for row in rows if row["group"] == key] for key, _ in INBOX_TABS}
    groups["done"].reverse()                            # 已完成：最近的在前；其他兩組：等最久的在前
    ordered = [row for key, _ in INBOX_TABS for row in groups[key]]
    for row in ordered:
        row["groups"] = row["group"]
    return _page(request, "evidence_ocr/review.html", actor, "review", {
        "tabs": INBOX_TABS, "tab": tab if tab in groups else "pending", "rows": ordered,
        "counts": {key: len(value) for key, value in groups.items()},
        "case_id": case_id or "", "uploader": uploader or "",
        "case_options": sorted({(row["case_id"], row["case_label"]) for row in rows}, key=lambda item: item[1]),
        "uploader_options": sorted({row["uploaded_by"] for row in rows}),
        "lookup_error": lookup_error, "reviewed_today": views.reviewed_today(evidence_store.list_all_records()),
    })


def _pending_queue(actor: Actor) -> list[str]:
    """主管待覆核的照片編號，等最久的在前（覆核頁的「上一張／下一張」用）。"""
    return [row["evidence_id"] for row in _visible_rows(actor)[0] if row["group"] == "pending"]


# ---------------------------------------------------------------------------
# 覆核怎麼判斷（說明）
# ---------------------------------------------------------------------------

@pages.get(GUIDE_PAGE, response_class=HTMLResponse, include_in_schema=False)
def review_guide(request: Request) -> Response:
    """給要覆核的人看的說明：四種決定什麼時候用、容易看錯的字、理由怎麼寫。"""
    actor = web.page_actor(request)
    if not can_open(actor, "guide"):
        return _go_home(request, actor, "guide")
    return _page(request, "evidence_ocr/guide.html", actor, "guide", {})


# ---------------------------------------------------------------------------
# 評估結果（第 7 步；組長 10/11：只讀已保存的結果、不跑評估、不碰資料庫、holdout 一律不回傳）
# 這兩個網址要寫在 /demo/evidence/{evidence_id} 之前：網址照寫的順序比對，放後面 "evaluation" 會被當成照片編號
# ---------------------------------------------------------------------------

@pages.get(EVALUATION_PAGE, response_class=HTMLResponse, include_in_schema=False)
def evaluation_page(request: Request, split: str | None = None, method: str | None = None,
                    compare: str | None = None) -> Response:
    """
    比較 baseline 與改良版（docs/02 第 8 節第 3 點）：指標、品質拒絕矩陣、版本、失敗案例。
    split：validation／development；method：要看的方法；compare：對照的方法（none＝不對照）。
    內容由 evaluation_view.py 從 reports/<split>/metrics.json 整理；網址帶不開放的值一律 404。
    """
    actor = web.page_actor(request)
    if not can_open(actor, "evaluation"):
        return _go_home(request, actor, "evaluation")
    try:
        context = evaluation_view.page_context(split, method, compare)
    except evaluation_view.NotOpen:
        # 不說明是哪個值不開放（避免透露有哪些資料）；頁面上給回到預設評估結果的連結
        return _page(request, "evidence_ocr/evaluation.html", actor, "evaluation", {"not_open": True},
                     status_code=404)
    return _page(request, "evidence_ocr/evaluation.html", actor, "evaluation", context)


@pages.get("/demo/evidence/evaluation/{split}/{image_id}/image", include_in_schema=False)
def evaluation_image(request: Request, split: str, image_id: str, size: str | None = None) -> Response:
    """
    評估頁失敗案例的原圖：跟照片預覽一樣依 EXIF 轉正、重新編碼、不帶 EXIF、不讓瀏覽器留存。
    只開放 development、validation 已保存結果裡認錯的照片；其他（包括 holdout）一律 404。
    """
    actor = web.page_actor(request)
    if actor is None:
        return Response(status_code=401)
    if actor.role not in EVALUATION_ROLES:
        return Response(status_code=403)
    try:
        pixels = evaluation_view.failure_image(split, image_id)
    except evaluation_view.NotOpen:
        return Response(status_code=404)
    return _jpeg_response(pixels, size)


# ---------------------------------------------------------------------------
# 一張照片
# ---------------------------------------------------------------------------

@pages.get("/demo/evidence/{evidence_id}", response_class=HTMLResponse, include_in_schema=False)
def evidence_detail(request: Request, evidence_id: str) -> Response:
    """
    一張照片：「覆核」「修改紀錄」「詳細資料」三個分頁，一次只看一件事。依角色顯示：
      主管、上傳的報修者本人：可以覆核；技師：唯讀（現場對照）；稽核：唯讀，預設打開修改紀錄。
    從收件匣來的（?from=review）上面有「上一張／下一張」，送出後自動到下一張。
    整合頁、M5 工單連過來的就是這個網址。看不到的照片跟不存在一樣回 404。
    """
    actor = web.page_actor(request)
    if not can_open(actor, "list"):
        return _go_home(request, actor, "list")

    record, case, error = _readable_record(evidence_id, actor)
    if error is not None:
        return _page(request, "evidence_ocr/not_found.html", actor, "list", {"error": error},
                     status_code=error.status_code)
    from_review = request.query_params.get("from") == "review" and actor.role == "supervisor"
    context = _detail_context(record, actor, case, from_review=from_review)
    return _page(request, "evidence_ocr/detail.html", actor, "review" if from_review else "list", context)


def _readable_record(evidence_id: str, actor: Actor) -> tuple[dict | None, dict | None, ApiError | None]:
    """讀一筆證據並檢查查看權限。回傳 (紀錄, 案件, 錯誤)；看不到時紀錄是 None、錯誤有值。"""
    if evidence_id == router.MOCK_EVIDENCE_ID:          # Golden Case 假資料：案件不在資料庫裡，只看角色
        return _mock_record(), {"case_id": router.MOCK_CASE_ID, "state": None}, None
    record = evidence_store.load_record(evidence_id)
    if record is None:
        return None, None, ApiError(404, "EVIDENCE_NOT_FOUND", "找不到這張照片", module=access.MODULE)
    try:
        return record, access.check_read(record, actor), None
    except ApiError as error:
        if error.code == "CASE_NOT_FOUND":              # 看不到案件 = 看不到照片，跟不存在講法一樣
            error = ApiError(404, "EVIDENCE_NOT_FOUND", "找不到這張照片，或你沒有權限查看", module=access.MODULE)
        return None, None, error


def _detail_context(record: dict[str, Any], actor: Actor, case: dict[str, Any], *,
                    from_review: bool) -> dict[str, Any]:
    """
    一張照片頁的內容：照片的整理結果，加上「這個人能做什麼」和收件匣的上一張／下一張。
    能不能覆核、辨識只是決定要不要顯示按鈕；真正的檢查在 API（docs/06 第 3 節）。
    """
    view = views.evidence_view(record)
    is_mock = record["evidence_id"] == router.MOCK_EVIDENCE_ID
    is_device = view["kind"] == "device"
    own_upload = record["created_by"] == actor.actor_id
    # 已結案、已拒絕的案件只能看，不能再辨識、覆核或更正（組長 10/8；API 也會擋，回 409 CASE_CLOSED）
    case_finished = (case or {}).get("state") in access.CLOSED_STATES
    can_review = (not is_mock and not case_finished and is_device and view["has_ocr"]
                  and access.can_review(record, actor))
    can_ocr = (not is_mock and not case_finished and is_device and actor.role in access.OCR_ROLES
               and (actor.role != "reporter" or own_upload))
    case_records = [] if is_mock else evidence_store.list_case_records(record["case_id"])
    latest_usable = next((views.evidence_view(other) for other in reversed(case_records)
                          if other["evidence_id"] != record["evidence_id"]
                          and evidence_store.photo_kind(other) == "device"
                          and views.evidence_view(other)["is_usable"]), None)

    queue = _pending_queue(actor) if from_review else []
    position = queue.index(record["evidence_id"]) if record["evidence_id"] in queue else None
    others = [item for item in queue if item != record["evidence_id"]]
    def review_url(evidence_id: str) -> str:
        return f"/demo/evidence/{evidence_id}?from=review"
    navigation = None
    if from_review:
        navigation = {
            "position": position + 1 if position is not None else None,
            "total": len(queue),
            "previous": review_url(queue[position - 1]) if position else None,
            "next": review_url(queue[position + 1]) if position is not None and position + 1 < len(queue) else None,
        }
    next_after_submit = (review_url(others[position] if position is not None and position < len(others) else others[0])
                         if from_review and others else (REVIEW_PAGE if from_review else None))

    detail_url = f"/demo/evidence/{record['evidence_id']}"
    return {
        "view": view,
        "case": case,
        "is_mock": is_mock,
        "role": actor.role,
        "can_review": can_review,
        "can_ocr": can_ocr,
        "case_finished": case_finished,
        "read_only": not can_review,
        "from_review": from_review,
        "navigation": navigation,
        "show_case_link": actor.role in ("supervisor", "auditor") and not is_mock,
        "upload_url": None if is_mock else f"{UPLOAD_PAGE}?case_id={record['case_id']}",
        "latest_usable": latest_usable,
        "default_tab": "history" if actor.role == "auditor" else "review",
        "detail_config": {
            "evidenceId": record["evidence_id"],
            "reviewerId": actor.actor_id,
            "actorName": actor.display_name,
            "reviewUrl": f"/api/v1/evidence/{record['evidence_id']}/review",
            "ocrUrl": f"/api/v1/evidence/{record['evidence_id']}/ocr",
            # 手動框選螢幕（第 6 步）：同一支辨識 API，body 多帶 screen_region；能辨識的人才有這個功能
            "manualScreenUrl": f"/api/v1/evidence/{record['evidence_id']}/ocr" if can_ocr else None,
            "pageUrl": detail_url,
            "nextUrl": next_after_submit,
            "imageUrl": f"{detail_url}/image",
            "width": view["width"],
            "height": view["height"],
            "expectedVersion": view["version"],
            "canReview": can_review,
            # 每一格：警報碼和 SAT、RAT、OAD（模型沒讀到的 value 是 null，一樣要核對）
            # value 是模型讀到的；currentValue、currentUnit 是目前的有效值（修正時以這個為基底）
            "fields": [{"key": f["key"], "label": f["label"], "kind": f["kind"], "value": f["model_value"],
                        "unit": f["unit"], "currentValue": f["final_value"],
                        "currentUnit": f.get("final_unit") or f["unit"], "box": f["box"],
                        "boxIsHint": f.get("box_is_hint", False), "needsCheck": f["needs_check"],
                        # 斜框（跟著螢幕斜度；畫面優先畫這個，沒有才畫直立長方形 box）
                        "outline": f.get("outline")}
                       for f in view["fields"]],
            "defaultReason": views.REASON_OPTIONS["confirm"][0],
            "screenRegion": view["overlays"]["screen_region"],
            "textBlocks": view["overlays"]["text_blocks"],
            "readingNames": list(READING_NAMES),
            "readingUnits": [{"value": unit, "label": views.UNIT_LABELS.get(unit, unit)} for unit in READING_UNITS],
            "fieldLabels": views.FIELD_LABELS,
            "reasonOptions": views.REASON_OPTIONS,
            # 這個頁面送出覆核用的 Idempotency-Key：連點、網路重送都是同一個（docs/02 第 5.5 節）
            "idempotencyKey": str(uuid4()),
        },
    }


def _mock_record() -> dict[str, Any]:
    """Golden Case 假資料那一筆，整理成跟真的證據紀錄一樣的格式，照片頁才能用同一份範本顯示（唯讀）。"""
    data = router._mock_ocr_data()
    return {
        "evidence_id": router.MOCK_EVIDENCE_ID,
        "case_id": router.MOCK_CASE_ID,
        "sha256": router.MOCK_SHA256,
        "filename": router.MOCK_FILENAME,
        "content_type": "image/png",
        "size_bytes": router.MOCK_SIZE_BYTES,
        "width": 640,
        "height": 360,
        "source": "internal_web",
        "asset_id": None,
        "photo_kind": "device",
        "created_by": "reporter_a",
        "created_at": "2026-10-05T01:00:00+00:00",
        "ocr_results": [{"ocr_result_id": "mock", "model_version": router.MOCK_MODEL_VERSION, "data": data,
                         "confidence": 0.92, "processing_ms": 1650, "warnings": [router.MOCK_WARNING],
                         "created_at": "2026-10-05T01:00:00+00:00"}],
        "reviews": [],
    }


# ---------------------------------------------------------------------------
# 原圖預覽
# ---------------------------------------------------------------------------

@pages.get("/demo/evidence/{evidence_id}/image", include_in_schema=False)
def evidence_image(request: Request, evidence_id: str, size: str | None = None) -> Response:
    """
    原圖預覽（組長 10/5 第 3 點）：
      - 檢查登入和這張照片的查看權限（跟照片頁一樣）
      - 原檔和 SHA-256 不動；預覽另外重新編碼：先依 EXIF 拍攝方向轉正（decode_image），再編碼成 JPEG，
        新的檔案不帶任何 EXIF（docs/02 第 4.1 節：不展示位置資料）
      - 轉正後的方向，跟 OCR 的框（alarm_box、bbox、text_blocks）是同一個座標，畫在預覽圖上剛好對得上
    size=thumb 時縮成長邊 320 px（清單用）。
    """
    actor = web.page_actor(request)
    if actor is None:
        return Response(status_code=401)
    if actor.role not in access.READ_ROLES:
        return Response(status_code=403)
    record, _, error = _readable_record(evidence_id, actor)
    if error is not None:
        return Response(status_code=error.status_code)

    path = MOCK_IMAGE if record["evidence_id"] == router.MOCK_EVIDENCE_ID else evidence_store.image_path(record)
    pixels = decode_image(path.read_bytes())
    if pixels is None:
        return Response(status_code=409)
    return _jpeg_response(pixels, size)


def _jpeg_response(pixels, size: str | None) -> Response:
    """
    把已經轉正的像素編碼成 JPEG 回傳（照片頁、評估頁共用）：
    重新編碼的檔案不帶任何 EXIF（docs/02 第 4.1 節）；size=thumb 時縮成長邊 320 px。
    """
    if size == "thumb":
        height, width = pixels.shape[:2]
        scale = THUMBNAIL_LONG_SIDE / max(width, height)
        if scale < 1:
            pixels = cv2.resize(pixels, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
    ok, encoded = cv2.imencode(".jpg", pixels, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        return Response(status_code=500)
    # 不讓瀏覽器或中間的機器留存：權限改了（例如案件換人），下次就看不到
    return Response(content=encoded.tobytes(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
