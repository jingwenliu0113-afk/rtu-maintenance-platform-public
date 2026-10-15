"""
M1 第 5 步後半：把回覆真的送回 LINE（line_api.py；docs/01 第 3 節第 6–8 點、第 5.5 節）。

用假的連線，不會真的連到 LINE：
- webhook 收到事件後，用 replyToken 把白名單回覆送回 LINE；同一個事件重送時，已經送到就不再回，
  上次沒送到就再送一次（replyToken 不能用就改主動推播），案件不會重建
- 「送一則訊息給某個案件的報修者」（push）可以重複用，第 8 步送 M5 的狀態通知
- access token 只從環境變數讀，不會出現在回應裡；沒設定就不送，webhook 照樣回 200
- LINE 回錯誤或連不上，記下 HTTP 狀態碼，webhook 不跟著失敗

    pytest app/modules/intake/tests/test_line_api.py -q
"""

import pytest
from fastapi.testclient import TestClient

from app.modules.intake import line, line_api
from app.modules.intake.store import store
from app.modules.intake.tests.test_line import SECRET, SIMULATOR, USER_1, WEBHOOK, app, event, signed

TOKEN = "test-access-token"
REPLY_TOKEN = "nHuyWiB7yP5Zw52FIkcQobQuGDXCTA"   # test_line.event() 帶的 replyToken


class FakeLine:
    """假的 LINE：記下送了什麼，回指定的 HTTP 狀態碼（或丟出連線錯誤）。"""

    def __init__(self, status: int = 200, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self.status = status
        self.error = error

    def post(self, url: str, payload: dict, token: str, timeout: float, retry_key: str | None = None) -> int:
        self.calls.append({"url": url, "payload": payload, "token": token, "timeout": timeout,
                           "retry_key": retry_key})
        if self.error is not None:
            raise self.error
        return self.status


def use(monkeypatch, fake: FakeLine, token: str | None = TOKEN) -> FakeLine:
    monkeypatch.setattr(line_api, "transport", fake)
    if token is None:
        monkeypatch.delenv("LINE_CHANNEL_ACCESS_TOKEN", raising=False)
    else:
        monkeypatch.setenv("LINE_CHANNEL_ACCESS_TOKEN", token)
    return fake


@pytest.fixture
def fake(monkeypatch) -> FakeLine:
    return use(monkeypatch, FakeLine())


TEXT = [{"type": "text", "text": "已建立報修"}]

# 第 8 步：案件存在共用資料庫，這裡的測試都用測試資料庫（沒啟動資料庫會跳過）
pytestmark = pytest.mark.usefixtures("m1_db")


# --------------------------------------------------------------------------
# reply、push
# --------------------------------------------------------------------------

def test_reply_posts_to_the_line_reply_api(fake):
    delivery = line_api.reply("reply-token-1", TEXT)
    assert (delivery.status, delivery.detail) == ("sent", None)
    call = fake.calls[0]
    assert call["url"] == "https://api.line.me/v2/bot/message/reply"
    assert call["payload"] == {"replyToken": "reply-token-1", "messages": TEXT}
    assert call["token"] == TOKEN


def test_push_posts_to_the_line_push_api(fake):
    delivery = line_api.push(USER_1, TEXT)
    assert delivery.status == "sent"
    assert fake.calls[0]["url"] == "https://api.line.me/v2/bot/message/push"
    assert fake.calls[0]["payload"] == {"to": USER_1, "messages": TEXT}


def test_without_access_token_nothing_is_sent(monkeypatch):
    fake = use(monkeypatch, FakeLine(), token=None)
    assert line_api.reply("reply-token-1", TEXT).status == "not_configured"
    assert line_api.push(USER_1, TEXT).status == "not_configured"
    assert fake.calls == []


def test_line_error_is_reported_not_raised(monkeypatch):
    use(monkeypatch, FakeLine(status=400))
    delivery = line_api.reply("reply-token-1", TEXT)
    assert (delivery.status, delivery.detail) == ("failed", "HTTP 400")


def test_network_error_is_reported_not_raised(monkeypatch):
    use(monkeypatch, FakeLine(error=OSError("timed out")))
    delivery = line_api.push(USER_1, TEXT)
    assert (delivery.status, delivery.detail) == ("failed", "連不上 LINE")


def test_only_the_line_api_host_is_allowed():
    """只連 https://api.line.me：網址被改成別台電腦就不送（token 不會被送出去）。"""
    with pytest.raises(ValueError):
        line_api.HttpTransport().post("https://example.com/v2/bot/message/reply", {}, TOKEN, 1)
    with pytest.raises(ValueError):
        line_api.HttpTransport().post("http://api.line.me/v2/bot/message/reply", {}, TOKEN, 1)


# --------------------------------------------------------------------------
# 送一則訊息給某個案件的報修者（第 8 步 M5 狀態通知用）
# --------------------------------------------------------------------------

def test_notify_reporter_pushes_the_whitelisted_status(fake):
    """M5 通知的三格（案件代碼、簡化狀態、內部連結）套進「查詢」那句白名單模板，主動送給報修者。"""
    link = "/demo/intake?case_code=ABC234"
    delivery = line_api.notify_reporter(USER_1, "ABC234", "已安排技師", link)
    assert delivery.status == "sent"
    payload = fake.calls[0]["payload"]
    assert payload["to"] == USER_1
    assert payload["messages"] == [{"type": "text", "text": line.TEMPLATES["status"].format(
        case_code="ABC234", status_label="已安排技師", link=link)}]


def test_case_started_on_the_internal_page_has_no_line_user(fake):
    delivery = line_api.notify_reporter(None, "ABC234", "已安排技師", "/demo/intake?case_code=ABC234")
    assert (delivery.status, delivery.detail) == ("skipped", "no_line_user")
    assert fake.calls == []


# --------------------------------------------------------------------------
# webhook 把回覆送回 LINE
# --------------------------------------------------------------------------

def post_signed(body: dict):
    raw, headers = signed(body)
    return TestClient(app).post(WEBHOOK, content=raw, headers=headers)


def test_webhook_sends_the_reply_back_to_line(fake, monkeypatch):
    monkeypatch.setenv("LINE_CHANNEL_SECRET", SECRET)
    response = post_signed(event("開始報修"))
    assert response.status_code == 200, response.text
    result = response.json()["data"]["results"][0]
    assert result["delivery"] == {"status": "sent", "detail": None}
    assert fake.calls[0]["payload"] == {"replyToken": REPLY_TOKEN, "messages": result["replies"]}
    assert TOKEN not in response.text, "access token 不能出現在回應裡"
    assert not any("還沒有送回 LINE" in w for w in response.json()["warnings"])


def test_redelivered_event_is_not_replied_twice(fake, monkeypatch):
    """LINE 重送同一個事件：第一次已經回過了，replyToken 也只能用一次。"""
    monkeypatch.setenv("LINE_CHANNEL_SECRET", SECRET)
    body = event("開始報修")
    post_signed(body)
    second = post_signed(body).json()["data"]["results"][0]
    assert second["duplicate"] is True
    assert second["delivery"] == {"status": "skipped", "detail": "duplicate"}
    assert len(fake.calls) == 1


def test_failed_reply_is_sent_again_when_line_redelivers_the_event(monkeypatch):
    """第一次送訊失敗：LINE 重送同一個事件時要再送一次，而且不能重建案件（組長審查 #30）。"""
    monkeypatch.setenv("LINE_CHANNEL_SECRET", SECRET)
    fake = use(monkeypatch, FakeLine(status=500))
    body = event("開始報修")
    first = post_signed(body).json()["data"]["results"][0]
    assert first["delivery"] == {"status": "failed", "detail": "HTTP 500"}
    cases = len(store.recent(limit=10_000))

    fake.status = 200
    second = post_signed(body).json()["data"]["results"][0]
    assert second["duplicate"] is True
    assert second["delivery"] == {"status": "sent", "detail": None}
    assert second["replies"] == first["replies"], "重送拿到的是同一個案件代碼"
    assert len(store.recent(limit=10_000)) == cases, "不能重建案件"

    third = post_signed(body).json()["data"]["results"][0]
    assert third["delivery"] == {"status": "skipped", "detail": "duplicate"}, "送成功之後再重送就不再送"
    assert len(fake.calls) == 2


class ExpiredReplyToken(FakeLine):
    """replyToken 已經過期或用過：reply 回 400，push 照常。LINE 晚一點才重送的事件常常是這樣。"""

    def post(self, url: str, payload: dict, token: str, timeout: float, retry_key: str | None = None) -> int:
        self.calls.append({"url": url, "payload": payload, "token": token, "timeout": timeout,
                           "retry_key": retry_key})
        return 400 if url.endswith("/reply") else 200


def test_redelivered_event_falls_back_to_push_when_the_reply_token_no_longer_works(monkeypatch):
    monkeypatch.setenv("LINE_CHANNEL_SECRET", SECRET)
    use(monkeypatch, FakeLine(error=OSError("連不上")))
    body = event("開始報修")
    post_signed(body)

    fake = use(monkeypatch, ExpiredReplyToken())
    response = post_signed(body)
    second = response.json()["data"]["results"][0]
    assert second["delivery"] == {"status": "sent", "detail": "push"}
    assert [call["url"].rsplit("/", 1)[1] for call in fake.calls] == ["reply", "push"]
    assert fake.calls[1]["payload"] == {"to": USER_1, "messages": second["replies"]}
    assert USER_1 not in response.text, "回應裡不能有 LINE 使用者識別值"


def test_webhook_without_access_token_still_answers_line(monkeypatch):
    """只設定 secret、沒設定 access token：照樣處理、回 200，只是不送回覆，警告裡說要設定什麼。"""
    fake = use(monkeypatch, FakeLine(), token=None)
    monkeypatch.setenv("LINE_CHANNEL_SECRET", SECRET)
    response = post_signed(event("開始報修"))
    assert response.status_code == 200
    assert response.json()["data"]["results"][0]["delivery"]["status"] == "not_configured"
    assert any("LINE_CHANNEL_ACCESS_TOKEN" in w for w in response.json()["warnings"])
    assert fake.calls == []


def test_line_failure_does_not_fail_the_webhook(monkeypatch):
    use(monkeypatch, FakeLine(status=500))
    monkeypatch.setenv("LINE_CHANNEL_SECRET", SECRET)
    response = post_signed(event("開始報修"))
    assert response.status_code == 200
    assert response.json()["data"]["results"][0]["delivery"] == {"status": "failed", "detail": "HTTP 500"}


def test_simulator_never_calls_line(fake):
    response = TestClient(app).post(SIMULATOR, json=event("開始報修"))
    assert response.status_code == 200
    assert response.json()["data"]["results"][0]["delivery"] == {"status": "skipped", "detail": "simulator"}
    assert fake.calls == []


# ---------- 組長 10/9：主動推播帶 X-Line-Retry-Key，LINE 擋掉重複 ----------

def test_http_transport_sends_the_retry_key_header(monkeypatch):
    """真的連線那一層：retry key 放在 X-Line-Retry-Key 標頭（不會真的連到 LINE）。"""
    sent = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class Opener:
        def open(self, request, timeout):
            sent.append(request)
            return Response()

    monkeypatch.setattr(line_api, "_OPENER", Opener())
    key = "123e4567-e89b-12d3-a456-426614174000"
    assert line_api.HttpTransport().post(f"{line_api.API_BASE}/push", {}, TOKEN, 1, retry_key=key) == 200
    assert sent[0].get_header("X-line-retry-key") == key
    line_api.HttpTransport().post(f"{line_api.API_BASE}/push", {}, TOKEN, 1)
    assert sent[1].get_header("X-line-retry-key") is None, "沒給 retry key 就不帶這個標頭"


def test_409_counts_as_sent_only_with_a_retry_key(fake):
    """帶 retry key 的 409 = LINE 上次已經收下了；沒帶 retry key 的 409 還是失敗。"""
    fake.status = 409
    key = "123e4567-e89b-12d3-a456-426614174000"
    assert line_api.push(USER_1, [], retry_key=key) == line_api.Delivery("sent", line_api.ALREADY_ACCEPTED)
    assert line_api.push(USER_1, []) == line_api.Delivery("failed", "HTTP 409")
    assert [call["retry_key"] for call in fake.calls] == [key, None]


def test_reply_already_sent_is_not_sent_again_after_a_restart(fake, monkeypatch):
    """組長 10/15：「回覆已經送到」跟事件去重存在一起，伺服器重開後 LINE 重送同一個事件也不再回一次。"""
    monkeypatch.setenv("LINE_CHANNEL_SECRET", SECRET)
    body = event("開始報修")
    post_signed(body)
    store.__init__()   # 伺服器重開，記憶體清空
    second = post_signed(body).json()["data"]["results"][0]
    assert second["duplicate"] is True
    assert second["delivery"] == {"status": "skipped", "detail": "duplicate"}
    assert len(fake.calls) == 1
