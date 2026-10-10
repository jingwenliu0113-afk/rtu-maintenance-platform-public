"""
M3 RTU 故障分析 — 展示頁面（docs/03 第 7 節；寫法照 app/web/README.md 與 M5 的 pages.py）

- 套共用版型（base.html）：上方導覽與 Demo 帳號切換都是共用的。
- 案件與分析內容只給主管、稽核看；稽核只能看，不會出現執行分析與覆核的按鈕（伺服器的 API 也一樣會擋）。
  其他人打開只看到共用版型和「請切換帳號」的提示。
- 網址 /demo/fault-analysis?case_id=…&fault_analysis_id=…：畫面上的資料由伺服器從資料庫讀出（跟 API 用同一套查詢）。
- 執行分析：瀏覽器把選好的感測時窗送到 POST /api/v1/cases/{case_id}/fault-analyses（帶 Idempotency-Key），
  成功後換到這筆分析的網址；主管覆核用共用的 api-form。
- Bootstrap 用共用的 /static；Chart.js 放在本模組 static/，由這裡提供（斷網可用，不用 CDN）。
- 範例時窗（Golden Case、validation 範例、資料品質反例）由伺服器端嵌進頁面，不另開 API。
"""

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, HTMLResponse

from app import web
from app.common import cases
from app.common.errors import ApiError
from app.modules.fault_analysis import service, store
from app.modules.fault_analysis.domain import LABEL_NAMES_ZH, MODULE

MODULE_DIR = Path(__file__).resolve().parent
SAMPLES_PATH = MODULE_DIR / "samples" / "demo_windows.json"
STATIC_DIR = MODULE_DIR / "static"
STATIC_FILES = {"chart.umd.min.js": "text/javascript"}
PAGE_ROLES = ("supervisor", "auditor")

pages = APIRouter(tags=["M3 RTU 故障分析（頁面）"])
templates = web.templates_for(MODULE_DIR / "templates")


def _load_samples() -> list[dict[str, Any]]:
    if not SAMPLES_PATH.exists():
        return []
    return json.loads(SAMPLES_PATH.read_text(encoding="utf-8"))


def _find_analysis(case_id: str | None, fault_analysis_id: str | None) -> tuple[dict[str, Any] | None, str | None]:
    """依網址找要顯示的分析；找不到時回傳給畫面看的說明。"""
    if fault_analysis_id:
        record = store.get_analysis(fault_analysis_id)
        return (record, None) if record else (None, "找不到這筆故障分析")
    if case_id:
        if not store.case_exists(case_id):
            return None, "找不到這個案件"
        record = store.get_latest_analysis(case_id)
        return (record, None) if record else (None, "這個案件還沒有故障分析，選好感測時窗後按「執行分析」")
    return None, None


@pages.get("/demo/fault-analysis", response_class=HTMLResponse, include_in_schema=False)
def fault_analysis_page(request: Request, case_id: str | None = Query(default=None),
                        fault_analysis_id: str | None = Query(default=None)) -> HTMLResponse:
    """
    M3 的獨立展示頁。沒登入或角色不對時仍回這一頁（組長把它當作共用版型的範例頁），
    但只顯示「請切換帳號」，不讀資料庫、不顯示任何案件資料。
    """
    actor = web.page_actor(request)
    if actor is None or actor.role not in PAGE_ROLES:
        return templates.TemplateResponse(request, "fault_analysis/index.html", {"authorized": False})
    record, message = _find_analysis(case_id, fault_analysis_id)
    analysis = None
    if record is not None:
        envelope = service.to_envelope(record, store.audit_events(record["case_id"], record["fault_analysis_id"]))
        analysis = envelope.model_dump(mode="json")
        case_id = record["case_id"]
    return templates.TemplateResponse(request, "fault_analysis/index.html", {
        "authorized": True,
        "case_id": case_id or "",
        "recent_cases": cases.list_recent(20),
        "analysis": analysis,
        "observations": record.get("observations", []) if record else [],
        "message": message,
        "samples": _load_samples(),
        "label_names": LABEL_NAMES_ZH,
        "can_write": actor.role == "supervisor",
    })


@pages.get("/demo/fault-analysis/static/{filename}", include_in_schema=False)
def fault_analysis_static(filename: str) -> FileResponse:
    """只提供白名單內的檔案，避免路徑穿越。"""
    media_type = STATIC_FILES.get(filename)
    path = STATIC_DIR / filename
    if media_type is None or not path.exists():
        raise ApiError(404, "NOT_FOUND", "找不到這個檔案", module=MODULE)
    return FileResponse(path, media_type=media_type)
