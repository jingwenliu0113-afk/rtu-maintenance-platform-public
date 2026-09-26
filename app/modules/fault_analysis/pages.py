"""
M3 RTU 故障分析 — 展示頁面

【頁面的寫法範本】
- 頁面（HTML）跟 API 分開寫：
    router.py → API，網址 /api/v1 開頭，一律回 SuccessEnvelope
    pages.py  → 頁面，網址 /demo 開頭，回 HTML，不加 /api 前綴，不出現在 API 文件裡（include_in_schema=False）
- 頁面的網址照自己的契約（M3 是 docs/03 第 7 節的 /demo/fault-analysis）。
- 範本（HTML）放在 templates/你的模組/ 底下，用 {% extends "base.html" %} 套共用版型：
  上方的導覽和 Demo 帳號切換都有了，不用自己寫。
- 只給某個角色看的頁面：先用 web.page_actor 取得現在是誰，角色不對就回 web.role_required（沒登入 401、角色不對 403）。
- 按鈕要改資料時，用 api-form 呼叫自己的 API（寫法看 app/web/README.md；完整例子看 M5 的 app/modules/work_order/pages.py）。
- 寫好之後跟組長說，組長會在 app/main.py 把它接上。
"""

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app import web

pages = APIRouter(tags=["M3 RTU 故障分析（頁面）"])
templates = web.templates_for(Path(__file__).parent / "templates")


@pages.get("/demo/fault-analysis", response_class=HTMLResponse, include_in_schema=False)
def fault_analysis_page(request: Request) -> HTMLResponse:
    """M3 的獨立展示頁。目前只是佔位；之後照 docs/03 第 7 節做出真的內容。"""
    return templates.TemplateResponse(request, "fault_analysis/index.html")
