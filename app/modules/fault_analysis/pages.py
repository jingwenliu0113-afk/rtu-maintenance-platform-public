"""
M3 RTU 故障分析 — 展示頁面

【頁面的寫法範本】
- 頁面（HTML）跟 API 分開寫：
    router.py → API，網址 /api/v1 開頭，一律回 SuccessEnvelope
    pages.py  → 頁面，網址 /demo 開頭，回 HTML，不加 /api 前綴
- 頁面的網址照自己的契約（M3 是 docs/03 第 7 節的 /demo/fault-analysis）。
- 寫好之後跟組長說，組長會在 app/main.py 把它接上。
- 正式版要用 Jinja2＋Bootstrap（docs/06 第 2 節）並套共用版型；這裡先用最簡單的 HTML 示範接法。
"""

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

pages = APIRouter(tags=["M3 RTU 故障分析（頁面）"])


@pages.get("/demo/fault-analysis", response_class=HTMLResponse, include_in_schema=False)
def fault_analysis_page() -> str:
    """M3 的獨立展示頁。目前只是佔位，之後換成 Jinja2 範本。"""
    return """<!doctype html>
<html lang="zh-Hant">
<head><meta charset="utf-8"><title>M3 RTU 故障分析</title></head>
<body>
  <h1>M3 RTU 故障分析</h1>
  <p>頁面佔位中。資料來自 <code>POST /api/v1/cases/{case_id}/fault-analyses</code>。</p>
</body>
</html>"""
