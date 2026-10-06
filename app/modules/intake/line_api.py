"""
把回覆真的送回 LINE（docs/01 第 3 節第 6–8 點、第 5.5 節；tasks/M1 第 5 步後半）。

- reply：webhook 收到事件後，用事件的 replyToken 回覆（LINE 規定一個 replyToken 只能用一次）
- push：主動送一則訊息給某個案件的報修者。第 8 步送 M5 的狀態通知用這個（notify_reporter）

規矩：
- 只送 line.py 白名單模板做出來的句子（案件代碼、簡化狀態、內部連結），不送設備、故障描述或任何報修內容
- access token 只從環境變數 LINE_CHANNEL_ACCESS_TOKEN 讀（.env），不寫進程式、不放進回應或日誌
- 只連 https://api.line.me，不跟著轉址走（免得 token 被送到別台電腦）
- 沒設定 token：不送，回 not_configured（展示改用本機 LINE 模擬器）
- LINE 回錯誤或連不上：回 failed 加上 HTTP 狀態碼，不讓 webhook 跟著失敗（LINE 要 webhook 回 200）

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
from app.modules.intake.store import CaseRecord

API_BASE = "https://api.line.me/v2/bot/message"
API_HOST = "api.line.me"
TIMEOUT_SECONDS = 5
TOKEN_ENV = "LINE_CHANNEL_ACCESS_TOKEN"
# 主動送給報修者的只能是案件狀態（M5 的狀態通知）
PUSH_TEMPLATES = ("status",)


@dataclass(frozen=True)
class Delivery:
    """送出的結果。detail 只放 HTTP 狀態碼或原因代號，不放 token、LINE 使用者識別值。"""
    status: Literal["sent", "not_configured", "failed", "skipped"]
    detail: str | None = None

    def to_data(self) -> dict[str, Any]:
        return asdict(self)


class Transport(Protocol):
    def post(self, url: str, payload: dict[str, Any], token: str, timeout: float) -> int:
        """送出 JSON，回傳 HTTP 狀態碼；連不上就丟 OSError。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(newurl, code, "不允許轉址", headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect())


class HttpTransport:
    """真的連到 LINE Messaging API。"""

    def post(self, url: str, payload: dict[str, Any], token: str, timeout: float) -> int:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or parsed.hostname != API_HOST:
            raise ValueError("只能連 https://api.line.me")
        request = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                         headers={"Content-Type": "application/json",
                                                  "Authorization": f"Bearer {token}"}, method="POST")
        try:
            with _OPENER.open(request, timeout=timeout) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code


transport: Transport = HttpTransport()


def _send(path: str, payload: dict[str, Any]) -> Delivery:
    token = os.environ.get(TOKEN_ENV)
    if not token:
        return Delivery("not_configured")
    try:
        status = transport.post(f"{API_BASE}/{path}", payload, token, TIMEOUT_SECONDS)
    except OSError:
        return Delivery("failed", "連不上 LINE")
    return Delivery("sent") if 200 <= status < 300 else Delivery("failed", f"HTTP {status}")


def reply(reply_token: str, messages: list[dict[str, str]]) -> Delivery:
    """用 webhook 事件的 replyToken 回覆。"""
    return _send("reply", {"replyToken": reply_token, "messages": messages})


def push(line_user_id: str, messages: list[dict[str, str]]) -> Delivery:
    """主動送訊息給一個 LINE 使用者。"""
    return _send("push", {"to": line_user_id, "messages": messages})


def notify_reporter(record: CaseRecord, template: str = "status") -> Delivery:
    """
    送一則白名單訊息給這個案件的報修者（第 8 步送 M5 的狀態通知用）。
    只有從 LINE 開始的案件才知道報修者的 LINE 帳號；在內部報修頁開始的案件不送。
    """
    if template not in PUSH_TEMPLATES:
        raise ValueError(f"主動送給報修者的只能是 {'、'.join(PUSH_TEMPLATES)}")
    if not record.line_user_id:
        return Delivery("skipped", "no_line_user")
    return push(record.line_user_id, line.build_replies(template, record))
