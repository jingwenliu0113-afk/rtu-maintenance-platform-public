"""
共用版型（docs/06 第 2 節；docs/07 第 4 節「共用 UI 與版型」，組長負責）

五個模組的頁面（pages.py）都套這裡的版型，畫面長得一樣、帳號切換也一樣：
- templates/base.html：共用版型。上方有導覽和 Demo 帳號切換；模組的範本用 {% extends "base.html" %} 套用
- templates/role_required.html：沒登入（401）或角色不對（403）時顯示，請使用者切換帳號
- static/：Bootstrap（放在 repo 裡，Mac 斷網也能用）、共用的一點點 CSS 和 JavaScript（web/demo.js）

模組的 pages.py 這樣用（完整說明在 app/web/README.md）：

    from pathlib import Path
    from app import web

    templates = web.templates_for(Path(__file__).parent / "templates")

    @pages.get("/demo/你的頁面", response_class=HTMLResponse, include_in_schema=False)
    def your_page(request: Request):
        actor = web.page_actor(request)          # 沒登入是 None
        if actor is None or actor.role != "supervisor":
            return web.role_required(request, actor, "主管")
        return templates.TemplateResponse(request, "你的模組/你的頁面.html", {...})
"""

import mimetypes
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.common.auth import DEMO_ACCOUNTS, SYSTEM_AGENT, Actor, current_actor
from app.common.errors import ApiError

WEB_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"

# 上方導覽：每接上一個模組的頁面，就多一行（跟 main.py 一樣由組長維護）
NAV_LINKS = [
    {"label": "M1 報修受理", "url": "/demo/intake"},
    {"label": "M2 照片辨識", "url": "/demo/evidence"},
    {"label": "M3 故障分析", "url": "/demo/fault-analysis"},
    {"label": "M4 查手冊", "url": "/demo/knowledge"},
    {"label": "M5 主管工單", "url": "/demo/supervisor/work-orders"},
    {"label": "M5 技師工單", "url": "/demo/technician/work-orders"},
    {"label": "整合頁", "url": "/demo/cases"},
]

# 畫面上顯示的中文名稱（案件狀態照 docs/06 第 4 節，全組共用）
STATE_LABELS = {
    "INTAKE_DRAFT": "報修草稿",
    "NEEDS_INFORMATION": "待補資料",
    "PENDING_ANALYSIS": "待分析",
    "PENDING_SUPERVISOR_APPROVAL": "待主管核准",
    "APPROVED": "已核准（待指派）",
    "REJECTED": "已拒絕",
    "ASSIGNED": "已指派",
    "IN_PROGRESS": "作業中",
    "PENDING_VERIFICATION": "待驗證",
    "CLOSED": "已結案",
}
ROLE_LABELS = {
    "reporter": "報修者",
    "supervisor": "主管",
    "technician": "技師",
    "auditor": "稽核",
    "admin": "Demo 管理",
    "system_agent": "系統 Agent",
}

# 台灣沒有日光節約時間，固定是 UTC+8（Windows 沒有內建時區資料，所以不用 zoneinfo）
TAIPEI = timezone(timedelta(hours=8), "Asia/Taipei")


def install_web(app: FastAPI) -> None:
    """讓 app 在 /static 提供共用的 CSS、JavaScript。main.py 建好 app 之後呼叫一次。"""
    # 有些 Windows 電腦的設定會把 .js 當成純文字；直接指定，每台電腦送出的檔案類型都一樣
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def page_actor(request: Request) -> Actor | None:
    """頁面用：現在登入的是誰，沒登入回 None。（API 用 current_actor，沒登入直接回 401。）"""
    try:
        return current_actor(request)
    except ApiError:
        return None


def account_name(actor_id: str | None) -> str:
    """帳號的顯示名稱，例如 supervisor_a → 主管 A、system_agent → 系統 Agent。"""
    if actor_id == SYSTEM_AGENT.actor_id:
        return SYSTEM_AGENT.display_name
    account = DEMO_ACCOUNTS.get(actor_id or "")
    return account.display_name if account else (actor_id or "")


def taipei_time(value: str | datetime | None) -> str:
    """資料庫存 UTC；畫面上轉成台北時間，例如 2026-09-26 01:49:57（docs/06 第 2 節）。"""
    if not value:
        return ""
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return moment.astimezone(TAIPEI).strftime("%Y-%m-%d %H:%M:%S")


def _shared_context(request: Request) -> dict[str, Any]:
    """每一頁都有的東西：現在是誰、可以切換的帳號、導覽。模組的範本不要用這幾個名字放自己的資料。"""
    return {"actor": page_actor(request), "demo_accounts": list(DEMO_ACCOUNTS.values()), "nav_links": NAV_LINKS}


def _make_templates(directories: list[Path]) -> Jinja2Templates:
    templates = Jinja2Templates(directory=directories, context_processors=[_shared_context])
    templates.env.filters.update(
        state_label=lambda state: STATE_LABELS.get(state, state or ""),
        role_label=lambda role: ROLE_LABELS.get(role, role or ""),
        account_name=account_name,
        taipei_time=taipei_time,
    )
    # 每個 api-form 一個 Idempotency-Key：每次打開頁面都不一樣；連點時送的是同一個，伺服器只做一次
    templates.env.globals["new_key"] = lambda: str(uuid4())
    return templates


# 共用的範本（base.html、role_required.html）
templates = _make_templates([TEMPLATES_DIR])


def templates_for(module_templates: Path) -> Jinja2Templates:
    """模組自己的範本：先找模組的 templates/，找不到再找共用的，所以可以 {% extends "base.html" %}。"""
    return _make_templates([module_templates, TEMPLATES_DIR])


def role_required(request: Request, actor: Actor | None, role_name: str) -> HTMLResponse:
    """沒登入回 401、角色不對回 403；畫面上說明要切換成哪個角色（上方可以直接切換帳號）。"""
    return templates.TemplateResponse(request, "role_required.html", {"role_name": role_name},
                                      status_code=401 if actor is None else 403)
