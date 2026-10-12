"""
共用版型｜測試（docs/06 第 2 節；docs/07 第 4 節「共用 UI 與版型」）

- 頁面用 Jinja2＋Bootstrap＋少量 JavaScript；Bootstrap 放在 repo 裡，Mac 斷網展示也能用
- 每一頁上方都能切換 Demo 帳號：只能選預先建立的帳號，由伺服器的 session 記住（不能靠前端變數假裝權限）
- 沒登入回 401、角色不對回 403，畫面上說明要切換成哪個角色
- 畫面上的時間一律轉成台北時間（docs/06 第 2 節）

在本機執行（在 rtu-maintenance-platform 資料夾裡）：
    pytest tests/common/test_web.py -q
"""

import hashlib
import re
from typing import get_args

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

from app import web
from app.common.auth import DEMO_ACCOUNTS, install_demo_login
from app.common.auth import router as demo_login_router
from app.common.errors import register_error_handlers
from app.common.schemas import CaseState
from app.main import app

# Bootstrap 5.3.8 官方發佈檔的 SHA-256（jsDelivr 公布的值）；檔案被換掉或損壞，這裡會發現
BOOTSTRAP_SHA256 = {
    "bootstrap.min.css": "d85327d99c7a3ee1f9b5d0500d1370acea3ad2db39c163c2f51f232baedbdede",
    "bootstrap.bundle.min.js": "e4fd49181388c48ec5040bd3fe66f57c29c8e67fcd8502b3354b96ec7ab47cc7",
}

# 只用共用版型的小 app：一頁直接顯示 base.html，一頁只給主管看
page_app = FastAPI()
register_error_handlers(page_app)
install_demo_login(page_app)
page_app.include_router(demo_login_router)


@page_app.get("/demo/base")
def base_page(request: Request):
    return web.templates.TemplateResponse(request, "base.html")


@page_app.get("/demo/supervisor-only")
def supervisor_only_page(request: Request):
    actor = web.page_actor(request)
    if actor is None or actor.role != "supervisor":
        return web.role_required(request, actor, "主管")
    return HTMLResponse("給主管看的內容")


def browser(account_id=None):
    """開一個「瀏覽器」；有給帳號就用真的 Demo 登入。"""
    client = TestClient(page_app)
    if account_id:
        assert client.post("/api/v1/demo/session", json={"account_id": account_id}).status_code == 200
    return client


def test_bootstrap_is_in_the_repo_and_unchanged():
    """Bootstrap 放在 repo 裡（斷網也能用），而且跟官方發佈的檔案一模一樣。"""
    for name, expected in BOOTSTRAP_SHA256.items():
        path = web.STATIC_DIR / "vendor" / "bootstrap" / name
        assert path.is_file(), f"找不到 {path}"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected, f"{name} 跟官方發佈的不一樣"


def test_main_app_serves_shared_static_files():
    """主程式在 /static 提供共用的 CSS、JavaScript。"""
    client = TestClient(app)
    for url, content_type in [
        ("/static/vendor/bootstrap/bootstrap.min.css", "text/css"),
        ("/static/vendor/bootstrap/bootstrap.bundle.min.js", "javascript"),
        ("/static/web/demo.css", "text/css"),
        ("/static/web/demo.js", "javascript"),
    ]:
        response = client.get(url)
        assert response.status_code == 200, url
        assert content_type in response.headers["content-type"], url


def test_base_layout_uses_local_files_only():
    """版型只載入 repo 裡的檔案，不從網路載入任何東西（Mac 斷網展示也要能用）。"""
    html = browser().get("/demo/base").text
    assert "/static/vendor/bootstrap/bootstrap.min.css" in html
    assert "/static/web/demo.js" in html
    assert not re.findall(r'(?:src|href)="(?:https?:)?//', html), "版型不可以從網路載入檔案"


def test_account_switcher_offers_only_demo_accounts():
    """帳號切換只能選預先建立的 8 個 Demo 帳號；系統內部身分 system_agent 不在裡面。"""
    html = browser().get("/demo/base").text
    assert "尚未登入" in html
    assert re.findall(r'<option value="([^"]*)"', html) == list(DEMO_ACCOUNTS)
    assert "system_agent" not in html
    # 選項直接顯示帳號名稱（名稱裡已經有角色），不會出現「稽核（稽核）」這種重複
    assert re.findall(r"<option [^>]*>([^<]*)</option>", html) == [
        account.display_name for account in DEMO_ACCOUNTS.values()]


def test_layout_shows_who_is_logged_in():
    """登入後，版型上方顯示目前是誰，帳號切換也預選這個帳號。"""
    html = browser("supervisor_a").get("/demo/base").text
    assert "目前登入：主管 A" in html
    assert re.findall(r'<option value="([^"]*)" selected', html) == ["supervisor_a"]


def test_role_required_page():
    """沒登入 → 401，請先登入；角色不對 → 403，說明要切換成哪個角色；角色對才看得到內容。"""
    response = browser().get("/demo/supervisor-only")
    assert response.status_code == 401
    assert response.headers["content-type"].startswith("text/html")
    assert "請先登入" in response.text

    response = browser("technician_a").get("/demo/supervisor-only")
    assert response.status_code == 403
    assert "主管" in response.text and "技師 A" in response.text
    assert "給主管看的內容" not in response.text

    assert browser("supervisor_a").get("/demo/supervisor-only").text == "給主管看的內容"


def test_example_page_uses_shared_layout():
    """組員照抄的範例頁（M3 /demo/fault-analysis）也套共用版型：有 Bootstrap、上方導覽和 Demo 帳號切換。"""
    response = TestClient(app).get("/demo/fault-analysis")
    assert response.status_code == 200
    html = response.text
    assert "/static/vendor/bootstrap/bootstrap.min.css" in html
    assert 'id="demo-account-form"' in html
    assert 'href="/demo/supervisor/work-orders"' in html  # 上方導覽
    assert "M3 RTU 故障分析" in html


def test_m2_page_is_served_by_the_main_app_with_shared_layout(use_test_database):
    """M2 的照片清單頁 /demo/evidence 由主程式提供（閔暄第 4 步合併後由組長接上），套共用版型：有上方導覽和 Demo 帳號切換。
    M2 第 8 步（#85）起照片清單從共用資料庫讀，所以用測試資料庫；本機沒開資料庫時跳過（自動檢查一定會跑）。"""
    client = TestClient(app)   # 主程式，不是上面測試用的小程式
    assert client.post("/api/v1/demo/session", json={"account_id": "supervisor_a"}).status_code == 200
    response = client.get("/demo/evidence")
    assert response.status_code == 200, response.text[:200]
    html = response.text
    assert 'href="/demo/evidence"' in html and 'href="/demo/intake"' in html  # 上方導覽
    assert "/static/web/demo.js" in html  # 共用版型


def test_nav_links_point_to_real_pages():
    """上方導覽的每個連結，主程式都真的有這一頁（沒登入可能是 401，但不可以是 404）。"""
    client = TestClient(app)
    assert web.NAV_LINKS
    for link in web.NAV_LINKS:
        assert client.get(link["url"]).status_code != 404, link["url"]


def test_every_module_page_has_a_nav_link():
    """接上主程式的模組頁面，上方導覽都有入口，不用自己打網址（M1、M2、M3、M4、M5 和整合頁）。"""
    urls = {link["url"] for link in web.NAV_LINKS}
    assert {"/demo/intake", "/demo/evidence", "/demo/fault-analysis", "/demo/knowledge", "/demo/supervisor/work-orders",
            "/demo/technician/work-orders", "/demo/cases"} <= urls


def test_times_are_shown_in_taipei_time():
    """資料庫存 UTC；畫面上轉成台北時間（UTC+8，沒有日光節約時間）。"""
    assert web.taipei_time("2026-09-25T17:49:57.123456+00:00") == "2026-09-26 01:49:57"
    assert web.taipei_time(None) == ""


def test_labels_for_states_and_accounts():
    """畫面上用中文名稱：10 種案件狀態都有、角色、帳號（system_agent 顯示成「系統 Agent」）。"""
    assert set(web.STATE_LABELS) == set(get_args(CaseState))
    assert web.STATE_LABELS["PENDING_SUPERVISOR_APPROVAL"] == "待主管核准"
    assert web.ROLE_LABELS["technician"] == "技師"
    assert web.account_name("supervisor_a") == "主管 A"
    assert web.account_name("system_agent") == "系統 Agent"
