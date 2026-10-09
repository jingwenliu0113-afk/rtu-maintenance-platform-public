"""
把回覆真的送回 LINE（docs/01 第 3 節第 6–8 點、第 5.5 節；tasks/M1 第 5 步後半）。

- reply：webhook 收到事件後，用事件的 replyToken 回覆（LINE 規定一個 replyToken 只能用一次）
- push：主動送一則訊息給一個 LINE 使用者。第 8 步送 M5 的狀態通知用這個（notify_reporter，notify.py 呼叫）

規矩：
- 只送 line.py 白名單模板做出來的句子（案件代碼、簡化狀態、內部連結），不送設備、故障描述或任何報修內容
- access token 只從環境變數 LINE_CHANNEL_ACCESS_TOKEN 讀（.env），不寫進程式、不放進回應或日誌
- 只連 https://api.line.me，不跟著轉址走（免得 token 被送到別台電腦）
- 沒設定 token：不送，回 not_configured（展示改用本機 LINE 模擬器）
- LINE 回錯誤或連不上：回 failed 加上 HTTP 狀態碼，不讓 webhook 跟著失敗（LINE 要 webhook 回 200）
- 主動推播可以帶 retry key（X-Line-Retry-Key，UUID，24 小時內有效）：同一個 key 重送，LINE 不會再送一次，
  回 409 代表上次已經收下了，當成送到（LINE 文件「Retry failed API requests」）

連線的部分是 transport，測試換成假的，不會真的連到 LINE。
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any, Literal, Protocol

from app.modules.intake import line

API_BASE = "https://api.line.me/v2/bot/message"
API_HOST = "api.line.me"
TIMEOUT_SECONDS = 5
TOKEN_ENV = "LINE_CHANNEL_ACCESS_TOKEN"
# 在內部報修頁開始的案件，不知道報修者的 LINE 帳號
NO_LINE_USER = "no_line_user"
# 帶同一個 retry key 重送，LINE 回 409：上次已經收下了
ALREADY_ACCEPTED = "already_accepted"


@dataclass(frozen=True)
class Delivery:
    """送出的結果。detail 只放 HTTP 狀態碼或原因代號，不放 token、LINE 使用者識別值。"""
    status: Literal["sent", "not_configured", "failed", "skipped"]
    detail: str | None = None

    def to_data(self) -> dict[str, Any]:
        return asdict(self)


class Transport(Protocol):
    def post(self, url: str, payload: dict[str, Any], token: str, timeout: float,
             retry_key: str | None = None) -> int:
        """送出 JSON（有 retry_key 就放在 X-Line-Retry-Key），回傳 HTTP 狀態碼；連不上就丟 OSError。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(newurl, code, "不允許轉址", headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect())


class HttpTransport:
    """真的連到 LINE Messaging API。"""

    def post(self, url: str, payload: dict[str, Any], token: str, timeout: float,
             retry_key: str | None = None) -> int:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or parsed.hostname != API_HOST:
            raise ValueError("只能連 https://api.line.me")
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
        if retry_key:
            headers["X-Line-Retry-Key"] = retry_key
        request = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                         headers=headers, method="POST")
        try:
            with _OPENER.open(request, timeout=timeout) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code


transport: Transport = HttpTransport()


def _send(path: str, payload: dict[str, Any], retry_key: str | None = None) -> Delivery:
    token = os.environ.get(TOKEN_ENV)
    if not token:
        return Delivery("not_configured")
    try:
        status = transport.post(f"{API_BASE}/{path}", payload, token, TIMEOUT_SECONDS, retry_key=retry_key)
    except OSError:
        return Delivery("failed", "連不上 LINE")
    if status == 409 and retry_key:   # 同一個 retry key 上次已經收下了（回應沒收到、或我們這邊沒記到）
        return Delivery("sent", ALREADY_ACCEPTED)
    return Delivery("sent") if 200 <= status < 300 else Delivery("failed", f"HTTP {status}")


def reply(reply_token: str, messages: list[dict[str, str]]) -> Delivery:
    """用 webhook 事件的 replyToken 回覆。"""
    return _send("reply", {"replyToken": reply_token, "messages": messages})


def push(line_user_id: str, messages: list[dict[str, str]], retry_key: str | None = None) -> Delivery:
    """主動送訊息給一個 LINE 使用者。retry_key 每一則固定一個，重試時帶同一個（內容、收件人也不能變）。"""
    return _send("push", {"to": line_user_id, "messages": messages}, retry_key)


def notify_reporter(line_user_id: str | None, case_code: str, status_label: str, link: str,
                    retry_key: str | None = None) -> Delivery:
    """
    把 M5 的狀態通知（三格）主動送給報修者，只用「查詢」那句白名單模板（line.build_notification）。
    只有從 LINE 開始的案件才知道報修者的 LINE 帳號；在內部報修頁開始的案件不送。
    retry_key：這筆通知固定的 UUID（notify.py 用 notification_id），重試時 LINE 會擋掉重複。
    """
    if not line_user_id:
        return Delivery("skipped", NO_LINE_USER)
    return push(line_user_id, line.build_notification(case_code, status_label, link), retry_key)
