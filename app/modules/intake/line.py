"""
LINE 的共用處理：真實 LINE webhook 和本機模擬器都走這裡（docs/06 第 7 節：不得維護兩套業務邏輯）。

LINE 上只能做這幾件事（docs/01 第 3 節第 7–8 點、第 5.5 節）：
- 「開始報修」：建立案件，回不透明的案件代碼和內部連結
- 「查詢 案件代碼」：回概略狀態（只有建立這個案件的 LINE 使用者查得到）
- 其他：回一般說明。故障描述、照片、語音一律不收，請他到公司內部報修頁

回覆只能用 TEMPLATES 裡的固定句子，能放進去的只有案件代碼、簡化狀態、內部連結三樣，
不會出現設備、地點、故障描述或任何報修內容。LINE 使用者識別值只存在案件紀錄裡（之後送通知要用），
不放進回應、畫面或一般日誌；要辨認時用 user_tag（雜湊後的前 8 碼）。
同一個 LINE 事件（webhookEventId）重送，回傳第一次的結果，不會開出兩個案件。
去重存在共用的 idempotency_keys（伺服器重開也記得）：佔住事件和建立案件在同一個交易，同時收到兩次也只建一個。
回覆有沒有送到也記在同一筆（reply_sent／mark_reply_sent）：上次沒送到的事件重送時，回覆要再送一次。
要求越權或取得內部資料的訊息：不照做（連「查詢」也不回狀態），回一般說明，另外記一筆去識別的安全事件。
"""

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb

from app.common import db
from app.common.auth import SYSTEM_AGENT
from app.modules.intake.rules import INJECTION
from app.modules.intake.store import CaseRecord, store
from app.modules.intake.textnorm import normalize
from app.modules.work_order.notifications import REPORTER_PAGE
from app.modules.work_order.notifications import STATUS_LABELS as M5_STATUS_LABELS

START_COMMAND = "開始報修"
# 送到 LINE 的內部連結前面接的公司內部／VPN 網址（.env；沒設定就只送站內路徑，本機展示用）
BASE_URL_ENV = "INTAKE_INTERNAL_BASE_URL"
STATUS_COMMAND = "查詢"

# 報修者看得到的簡化狀態：跟 M5 的通知用同一份（app/modules/work_order/notifications.py），
# 再加上 M1 自己的兩個狀態
STATUS_LABELS: dict[str, str] = {
    "INTAKE_DRAFT": "報修資料填寫中",
    "PENDING_ANALYSIS": "已受理，分析中",
    **M5_STATUS_LABELS,
}

# LINE 回覆的白名單：只有這幾句，{} 裡只能放案件代碼、簡化狀態、內部連結
TEMPLATES = {
    "case_created": "已建立報修，案件代碼 {case_code}。\n請在公司內部網路打開下面的連結，填寫是哪一台設備、發生什麼狀況：\n{link}",
    "status": "案件 {case_code} 目前狀態：{status_label}。\n詳細內容請看：{link}",
    "not_found": "找不到這個案件代碼，請確認代碼是否正確。只能查詢從這個 LINE 帳號開始的報修。",
    "help": f"這個帳號只能「{START_COMMAND}」或「{STATUS_COMMAND} 案件代碼」。\n"
            "設備和故障的細節請到公司內部報修頁填寫，不要在 LINE 上傳送。",
    "no_media": "LINE 不收照片、影片、語音或檔案。需要附照片的話，請在公司內部報修頁上傳。",
    "welcome": f"這裡是空調報修。傳「{START_COMMAND}」就會建立案件並給你內部報修頁的連結；"
               f"之後可以傳「{STATUS_COMMAND} 案件代碼」看進度。",
}
Action = Literal["case_created", "status", "not_found", "help", "no_media", "welcome", "ignored"]

_CODE = re.compile(r"[2-9A-HJKMNP-Z]{6}")
# LINE 事件去重：共用 idempotency_keys 的一筆（actor 是系統、key 是事件 ID），response 存第一次的結果和回覆送到沒
_EVENT_ACTOR = SYSTEM_AGENT.actor_id
_EVENT_FINGERPRINT = hashlib.sha256(json.dumps({"operation": "intake_line_event"}).encode("utf-8")).hexdigest()
MEDIA_TYPES = {"image", "video", "audio", "file"}


@dataclass(frozen=True)
class LineInput:
    """一個 LINE 事件正規化之後的樣子（真實 LINE 和模擬器一樣）。"""
    event_id: str
    event_type: str
    message_type: str | None
    text: str
    line_user_id: str | None


def user_tag(line_user_id: str | None) -> str:
    """日誌、畫面要辨認是哪個 LINE 使用者時用的代號，不放完整識別值（docs/01 第 5.5 節）。"""
    if not line_user_id:
        return "unknown"
    return hashlib.sha256(line_user_id.encode("utf-8")).hexdigest()[:8]


def link_for(case_code: str) -> str:
    """內部連結的站內路徑（跟 M5 的通知同一個頁面）。送到 LINE 的用 public_link。"""
    return f"{REPORTER_PAGE}?case_code={case_code}"


def with_base_url(path: str) -> str:
    """
    站內路徑前面接上公司內部／VPN 網址（INTAKE_INTERNAL_BASE_URL，docs/01 第 5.5 節）。
    沒設定，或設定裡帶了帳號密碼、查詢參數（連結不能帶登入資訊），就只送站內路徑。
    """
    base = (os.environ.get(BASE_URL_ENV) or "").strip().rstrip("/")
    if not base:
        return path
    parts = urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc             or parts.query or parts.fragment:
        return path
    return f"{base}{path}"


def public_link(case_code: str) -> str:
    """送到 LINE 的內部連結：公司內部網址＋站內路徑（tasks/M1 第 8 步第 3 點）。"""
    return with_base_url(link_for(case_code))


def normalize_event(event: Any) -> LineInput:
    """把 router.py 的 LineEvent 轉成 LineInput。"""
    message = event.message
    return LineInput(
        event_id=event.webhookEventId,
        event_type=event.type,
        message_type=message.type if message else None,
        text=(message.text or "").strip() if message and message.type == "text" else "",
        line_user_id=event.source.userId if event.source else None,
    )


def status_label(case_state: str) -> str:
    return STATUS_LABELS.get(case_state, "處理中")


def build_replies(action: Action, record: CaseRecord | None = None) -> list[dict[str, str]]:
    """白名單模板做出來的 webhook 回覆。主動送的狀態通知用 build_notification。"""
    if action == "ignored":
        return []
    values = {}
    if record is not None:
        values = {"case_code": record.case_code, "status_label": status_label(record.case_state),
                  "link": public_link(record.case_code)}
    return [{"type": "text", "text": TEMPLATES[action].format(**values)}]


def build_notification(case_code: str, label: str, link: str) -> list[dict[str, str]]:
    """
    M5 的狀態通知（notifications 表的三格：案件代碼、簡化狀態、站內路徑）做成 LINE 訊息：
    跟「查詢」的回覆用同一句白名單模板，連結前面接上公司內部網址。
    """
    return [{"type": "text", "text": TEMPLATES["status"].format(case_code=case_code, status_label=label,
                                                                link=with_base_url(link))}]


def _decide(item: LineInput, channel: str, conn) -> tuple[Action, CaseRecord | None]:
    if item.event_type == "follow":
        return "welcome", None
    if item.event_type != "message":
        return "ignored", None   # 封鎖、加入群組、已讀……不回覆
    if item.message_type in MEDIA_TYPES:
        return "no_media", None
    if item.message_type != "text":
        return "help", None      # 貼圖、位置……
    if item.text == START_COMMAND:
        return "case_created", store.create(None, actor=SYSTEM_AGENT, request_id=item.event_id,
                                            line_user_id=item.line_user_id, channel=channel, conn=conn)
    if item.text.startswith(STATUS_COMMAND):
        code = _CODE.search(item.text[len(STATUS_COMMAND):].upper())
        record = store.get_by_code(code.group(0)) if code else None
        # 只有建立這個案件的 LINE 使用者查得到；別人拿到代碼也查不到
        if record is None or not item.line_user_id or record.line_user_id != item.line_user_id:
            return "not_found", None
        return "status", record
    return "help", None


def _security_event(item: LineInput) -> dict[str, str] | None:
    """
    要求越權或取得內部資料的訊息（跟內部報修頁用同一套 rules.INJECTION 判斷）：記一筆安全事件（docs/01 第 10 節）。
    去識別：不存原話、不存 LINE 使用者識別值（只存 user_tag），原因只記命中規則的那幾個字。
    """
    if item.message_type != "text" or not item.text:
        return None
    norm = normalize(item.text)
    match = INJECTION.search(norm.text)
    if match is None:
        return None
    return {"event_id": item.event_id, "type": "prompt_injection_or_overreach",
            "reason": f"命中越權規則：{norm.quote_match(match)[:30]}", "user": user_tag(item.line_user_id),
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def _event_key(event_id: str) -> str:
    return f"line-event:{event_id}"


def handle(item: LineInput, channel: str) -> dict[str, Any]:
    """
    處理一個 LINE 事件，回傳要回覆的內容。同一個事件 ID 重送：回傳第一次的結果，duplicate=true。
    先在共用的 idempotency_keys 佔住這個事件，建立案件、存結果都在同一個交易（同時收到兩次，第二次等第一次做完）。
    回傳和存下的內容不含 LINE 使用者識別值，也不含任何報修內容。
    越權請求不照做、回一般說明，另外記成安全事件；重送的事件不會重複記。
    """
    with db.connect() as conn, conn.transaction():
        claimed = conn.execute(
            "INSERT INTO idempotency_keys (actor_id, idempotency_key, fingerprint) VALUES (%s, %s, %s) "
            "ON CONFLICT DO NOTHING RETURNING 1", (_EVENT_ACTOR, _event_key(item.event_id), _EVENT_FINGERPRINT)).fetchone()
        if not claimed:
            saved = conn.execute("SELECT response FROM idempotency_keys WHERE actor_id = %s AND idempotency_key = %s",
                                 (_EVENT_ACTOR, _event_key(item.event_id))).fetchone()
            return {**saved[0]["result"], "duplicate": True}
        security = _security_event(item)
        action, record = ("help", None) if security else _decide(item, channel, conn)
        result = {"event_id": item.event_id, "duplicate": False, "action": action,
                  "replies": build_replies(action, record), "user": user_tag(item.line_user_id)}
        if security:
            with store.memory_lock:
                store.line_security_events.append(security)
            result["security_event"] = {"type": security["type"], "reason": security["reason"]}
        conn.execute("UPDATE idempotency_keys SET status_code = 200, response = %s "
                     "WHERE actor_id = %s AND idempotency_key = %s",
                     (Jsonb({"result": result, "reply_sent": False}), _EVENT_ACTOR, _event_key(item.event_id)))
        return result


def reply_sent(event_id: str) -> bool:
    """這個事件的回覆是不是已經送到 LINE。"""
    with db.connect() as conn:
        row = conn.execute("SELECT response->'reply_sent' FROM idempotency_keys "
                           "WHERE actor_id = %s AND idempotency_key = %s", (_EVENT_ACTOR, _event_key(event_id))).fetchone()
    return bool(row and row[0])


def mark_reply_sent(event_id: str) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE idempotency_keys SET response = jsonb_set(response, '{reply_sent}', 'true') "
                     "WHERE actor_id = %s AND idempotency_key = %s", (_EVENT_ACTOR, _event_key(event_id)))
