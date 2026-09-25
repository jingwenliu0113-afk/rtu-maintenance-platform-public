"""
共用 Demo 登入的測試（docs/06 第 2、3 節）

- 只能登入預先建立的 Demo 帳號，登入後伺服器會記住「你是誰」
- 沒登入回 401；清單外的帳號、system_agent 都不能登入
- 自己在 request 裡填角色、或偽造登入 cookie，都假裝不成別人

在本機執行：
    pytest tests/common -v
"""

import base64
import json

import pytest
from fastapi.testclient import TestClient

from app.main import app

LOGIN_URL = "/api/v1/demo/session"
COOKIE_NAME = "rtu_demo_session"

# 預先建立的 Demo 帳號和角色：docs/06 第 3 節的五種人類角色都要有
EXPECTED_ACCOUNTS = [
    ("reporter_a", "reporter"),
    ("reporter_b", "reporter"),
    ("supervisor_a", "supervisor"),
    ("supervisor_b", "supervisor"),
    ("technician_a", "technician"),
    ("technician_b", "technician"),
    ("auditor", "auditor"),
    ("admin", "admin"),
]


def new_client() -> TestClient:
    """每個測試開一個新的「瀏覽器」，cookie 不共用，測試之間互不影響。"""
    return TestClient(app)


@pytest.mark.parametrize("account_id,role", EXPECTED_ACCOUNTS, ids=[account for account, _ in EXPECTED_ACCOUNTS])
def test_every_demo_account_can_log_in(account_id, role):
    """每個 Demo 帳號都能登入；登入後伺服器知道你是誰、是什麼角色。"""
    client = new_client()
    response = client.post(LOGIN_URL, json={"account_id": account_id})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["role"] == role

    me = client.get(LOGIN_URL)
    assert me.status_code == 200, me.text
    assert (me.json()["data"]["actor_id"], me.json()["data"]["role"]) == (account_id, role)


def test_not_logged_in_returns_401():
    """還沒登入就問「我是誰」，回 401 ErrorEnvelope。"""
    response = new_client().get(LOGIN_URL)
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "UNAUTHORIZED"


def test_switching_account_changes_role():
    """換帳號就是再登入一次；伺服器記得的是最後登入的那個。"""
    client = new_client()
    client.post(LOGIN_URL, json={"account_id": "technician_a"})
    client.post(LOGIN_URL, json={"account_id": "supervisor_a"})
    assert client.get(LOGIN_URL).json()["data"]["actor_id"] == "supervisor_a"


def test_role_in_request_is_ignored():
    """自己在 request 裡填 role 沒有用：技師登入就是技師（docs/06 第 3 節）。"""
    client = new_client()
    response = client.post(LOGIN_URL, json={"account_id": "technician_a", "role": "supervisor"})
    assert response.status_code == 200, response.text
    assert client.get(LOGIN_URL).json()["data"]["role"] == "technician"


@pytest.mark.parametrize("account_id", ["boss", "system_agent"])
def test_unknown_account_and_system_agent_cannot_log_in(account_id):
    """清單外的帳號不能登入；system_agent 是系統內部身分，也不能登入（docs/06 第 3 節）。"""
    client = new_client()
    response = client.post(LOGIN_URL, json={"account_id": account_id})
    assert response.status_code == 404, response.text
    assert client.get(LOGIN_URL).status_code == 401, "登入失敗之後，應該還是沒登入的狀態"


def test_logout_ends_session():
    """登出之後，伺服器就不知道你是誰了。"""
    client = new_client()
    client.post(LOGIN_URL, json={"account_id": "supervisor_a"})
    assert client.delete(LOGIN_URL).status_code == 200
    assert client.get(LOGIN_URL).status_code == 401


def test_forged_cookie_is_rejected():
    """自己做一個寫著 supervisor_a 的 cookie 沒有用：伺服器會驗簽章，驗不過就當作沒登入。"""
    real = new_client()
    real.post(LOGIN_URL, json={"account_id": "technician_a"})
    real_cookie = real.cookies.get(COOKIE_NAME)
    assert real_cookie, f"登入後應該拿到 {COOKIE_NAME} cookie"

    # 對照組：把真的 cookie 帶去另一個瀏覽器，伺服器認得，證明 cookie 確實有送到
    same_person = new_client().get(LOGIN_URL, headers={"Cookie": f"{COOKIE_NAME}={real_cookie}"})
    assert same_person.status_code == 200, same_person.text

    fake = base64.b64encode(json.dumps({"actor_id": "supervisor_a"}).encode()).decode()
    forged = new_client().get(LOGIN_URL, headers={"Cookie": f"{COOKIE_NAME}={fake}"})
    assert forged.status_code == 401, forged.text
