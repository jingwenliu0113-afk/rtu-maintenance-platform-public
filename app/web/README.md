# 共用版型（app/web）

五個模組的頁面都套這個版型，畫面長得一樣、帳號切換也一樣（docs/06 第 2 節；docs/07 第 4 節，組長負責）。
**組員不用改這個資料夾**；需要新的共用功能，跟組長說。

## 裡面有什麼

| 檔案 | 用途 |
|---|---|
| `__init__.py` | 範本設定、`page_actor`（現在是誰）、`role_required`（沒登入 401／角色不對 403 的頁面）、中文名稱、台北時間、上方導覽 `NAV_LINKS` |
| `templates/base.html` | 共用版型：上方導覽＋Demo 帳號切換 |
| `templates/role_required.html` | 請使用者切換帳號的頁面 |
| `pages.py`、`templates/integration/` | 整合頁：一個案件從報修到結案的完整時間線（見下面「整合頁」） |
| `static/web/demo.js` | 帳號切換；`api-form` 表單呼叫 API |
| `static/web/demo.css` | 少量共用樣式，其他一律用 Bootstrap |
| `static/vendor/bootstrap/` | Bootstrap（放在 repo 裡，Mac 斷網展示也能用） |

## 頁面怎麼寫

`pages.py`：

```python
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app import web

pages = APIRouter(tags=["M? 你的模組（頁面）"])
templates = web.templates_for(Path(__file__).parent / "templates")


@pages.get("/demo/你的頁面", response_class=HTMLResponse, include_in_schema=False)
def your_page(request: Request):
    actor = web.page_actor(request)  # 沒登入是 None
    if actor is None or actor.role != "supervisor":
        return web.role_required(request, actor, "主管")
    return templates.TemplateResponse(request, "你的模組/你的頁面.html", {"items": [...]})
```

範本放在 `你的模組/templates/你的模組/你的頁面.html`（多一層模組名稱，才不會跟別人的範本同名）：

```html
{% extends "base.html" %}
{% block title %}你的頁面｜RTU 維運平台{% endblock %}
{% block content %}
<h1 class="h4">你的頁面</h1>
{% endblock %}
```

- 每一頁都自動有 `actor`（現在是誰，沒登入是 None）、`demo_accounts`、`nav_links`，自己的資料不要用這幾個名字。
- 可以用的篩選器：`state_label`（案件狀態中文）、`role_label`、`account_name`（supervisor_a → 主管 A）、`taipei_time`（轉台北時間）。
- 使用者輸入的內容會自動轉成文字顯示，不會被當成 HTML 執行；不要用 `|safe`。
- 只載入 repo 裡的檔案，不要用網路上的 CDN（展示時 Mac 不連外網）。

## 整合頁

`/demo/cases`（最近的案件）、`/demo/cases/{case_id}`（一個案件），只給主管、稽核看（docs/06 第 9 節第 9 步）。一頁看完：

- 案件摘要與總處理時間
- M1～M5 各模組的輸出：資料來自共用案件頁 `app/common/cases.py`，你的紀錄存進共用資料表（`case_inputs`、`evidence`、`ocr_results`、`fault_analyses`、`knowledge_answers`、`citations`、`work_orders`）就會出現
- 人工決策：誰、什麼時候、做了什麼、寫了什麼備註
- 每個狀態停了多久
- 完整時間線：五個模組寫進同一條稽核紀錄，並做防竄改檢查。**寫稽核紀錄一律用 `app/common/audit.py`**，模組代號照 `app/common/schemas.py` 的 `ModuleName`，時間線才會顯示你的模組名稱

## 按鈕要改資料：用 api-form

表單加上 `class="api-form"`，`demo.js` 會幫你呼叫 API（送 JSON、帶 `Idempotency-Key`），成功就顯示「誰、做了什麼、成功」並重新整理，失敗就顯示伺服器回的錯誤訊息。
能不能做、狀態對不對，一律由伺服器（API）檢查；畫面沒有按鈕，不代表伺服器就不擋。

```html
<form class="api-form" data-method="POST" data-url="/api/v1/..." data-key="{{ new_key() }}" data-label="核准">
  <input type="hidden" name="expected_version" value="{{ item.version }}" data-type="int">
  <textarea name="note" required></textarea>
  <button type="submit" class="btn btn-primary">核准</button>
</form>
```

| 寫法 | 送出去變成 |
|---|---|
| `name="note"` | `{"note": "填的文字"}` |
| `name="completion.work_summary"` | `{"completion": {"work_summary": "..."}}`（「.」代表下一層） |
| `data-type="int"` | 數字 |
| `data-type="lines"` | 一行一個，變成清單 |
| `data-only-if-changed` | 有改才送（例如修改草稿） |
| `<fieldset data-checklist="欄位名稱">` 裡的 `<input type="checkbox" data-item="項目">` | `[{"item": "項目", "passed": 有沒有勾}]` |
| 表單加 `data-next="網址"` | 成功後改到那一頁（沒寫就重新整理） |

`new_key()` 每次打開頁面都產生新的 key；使用者連點時送的是同一個 key，伺服器只會做一次。

## 第三方檔案

| 檔案 | 版本 | 來源 | 授權 | 下載日期 | SHA-256 |
|---|---|---|---|---|---|
| `static/vendor/bootstrap/bootstrap.min.css` | Bootstrap 5.3.8 | https://cdn.jsdelivr.net/npm/bootstrap@5.3.8/dist/css/bootstrap.min.css | MIT | 2026-09-26 | `d85327d99c7a3ee1f9b5d0500d1370acea3ad2db39c163c2f51f232baedbdede` |
| `static/vendor/bootstrap/bootstrap.bundle.min.js` | Bootstrap 5.3.8 | https://cdn.jsdelivr.net/npm/bootstrap@5.3.8/dist/js/bootstrap.bundle.min.js | MIT | 2026-09-26 | `e4fd49181388c48ec5040bd3fe66f57c29c8e67fcd8502b3354b96ec7ab47cc7` |

兩個檔都是官方發佈的原檔，沒有修改（檔頭保留授權聲明）；`tests/common/test_web.py` 會檢查雜湊值，檔案被換掉或損壞就會失敗。
