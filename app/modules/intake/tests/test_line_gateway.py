"""
接真的 LINE 用的「只放行 webhook」閘道（line_gateway.py；tasks/M1 第 5 步）。

tunnel 指到這個閘道，不直接指到主程式：外面只連得到 LINE 的 webhook，
內部報修頁、不用密碼的 Demo 登入、API 文件都連不到。用假的轉送，不需要真的開主程式。

    pytest app/modules/intake/tests/test_line_gateway.py -q
"""

import pytest
from fastapi.testclient import TestClient

from app.modules.intake import line_gateway

WEBHOOK = "/api/v1/integrations/line/webhook"


class FakeApp:
    """假的主程式：記下收到什麼，回指定的結果（或連不上）。"""

    def __init__(self, status: int = 200, body: bytes = b'{"status":"success"}', error: Exception | None = None):
        self.calls: list[dict] = []
        self.status, self.body, self.error = status, body, error

    def __call__(self, url: str, body: bytes, headers: dict[str, str]):
        self.calls.append({"url": url, "body": body, "headers": headers})
        if self.error is not None:
            raise self.error
        return self.status, self.body, "application/json"


def gateway(fake: FakeApp, app_port: int = 8000) -> TestClient:
    return TestClient(line_gateway.create_app(app_port=app_port, forward=fake))


def test_webhook_is_forwarded_unchanged():
    """原始內容和簽章原封不動轉給這台電腦的主程式（簽章是對原始內容算的，改一個字就不對）。"""
    fake = FakeApp()
    raw = '{"destination":"U1","events":[]}'.encode("utf-8")
    response = gateway(fake).post(WEBHOOK, content=raw,
                                  headers={"X-Line-Signature": "c2lnbmF0dXJl", "Content-Type": "application/json"})
    assert response.status_code == 200 and response.content == b'{"status":"success"}'
    call = fake.calls[0]
    assert call["url"] == "http://127.0.0.1:8000/api/v1/integrations/line/webhook"
    assert call["body"] == raw
    assert call["headers"] == {"content-type": "application/json", "x-line-signature": "c2lnbmF0dXJl"}


def test_main_app_status_is_passed_back():
    """主程式說簽章不對（401）或沒設定（503），LINE 那邊也要看得到。"""
    fake = FakeApp(status=401, body=b'{"status":"error"}')
    assert gateway(fake).post(WEBHOOK, content=b"{}").status_code == 401


@pytest.mark.parametrize("method,path", [
    ("get", "/demo/intake"),
    ("post", "/api/v1/demo/session"),
    ("post", "/api/v1/cases"),
    ("get", "/docs"),
    ("get", "/"),
    ("get", WEBHOOK),
    ("post", WEBHOOK + "/../cases"),
])
def test_everything_else_is_not_found_and_not_forwarded(method, path):
    fake = FakeApp()
    response = getattr(gateway(fake), method)(path)
    assert response.status_code in (404, 405)
    assert fake.calls == []


def test_oversized_body_is_refused():
    fake = FakeApp()
    response = gateway(fake).post(WEBHOOK, content=b"x" * (line_gateway.MAX_BODY_BYTES + 1))
    assert response.status_code == 413
    assert fake.calls == []


def test_main_app_down_returns_502():
    response = gateway(FakeApp(error=OSError("connection refused"))).post(WEBHOOK, content=b"{}")
    assert response.status_code == 502


def test_listens_and_forwards_only_on_this_computer():
    assert line_gateway.HOST == "127.0.0.1"
    fake = FakeApp()
    gateway(fake, app_port=8123).post(WEBHOOK, content=b"{}")
    assert fake.calls[0]["url"].startswith("http://127.0.0.1:8123/")
