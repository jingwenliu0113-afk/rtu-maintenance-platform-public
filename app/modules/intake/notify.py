"""
M1 送出 M5 放進共用 notifications 表的狀態通知（tasks/M1 第 8 步第 3 點；docs/05 第 8 節、docs/06 第 7 節）

- 只送三格：案件代碼、簡化狀態、內部連結（前面接上 INTAKE_INTERNAL_BASE_URL）；用 line.py 的白名單模板
- 送給誰：從 LINE 開始的案件才知道（M1 的 intake_line_users）。真實 LINE 的案件主動推播（line_api）；
  本機模擬器的案件放進 store.simulator_outbox，模擬器頁面看得到（不會打到真的 LINE）
- 送到了：sent；送不出去：failed、attempts 加一、last_error 寫原因（只寫原因代號或 HTTP 狀態碼，不寫 token、LINE 使用者識別值）
- failed 的之後可以重試，試滿 MAX_ATTEMPTS 次就不再試；內部報修頁開始的案件沒有 LINE 帳號，記一次 no_line_user 就不再試
- 一筆一個交易，一筆出錯不影響其他筆：那一筆另外記 failed（last_error 只寫錯誤種類），其餘照送，API 不會回 500；
  同時有兩個人按送出，SKIP LOCKED 讓同一筆只送一次
- LINE 收下了但回應沒收到、或寫回資料庫時中斷：重跑時會再送，所以每筆通知帶固定的 retry key
  （就是 notification_id，資料庫裡固定的 UUID）放在 X-Line-Retry-Key，LINE 會擋掉重複、回 409（當成送到）。
  模擬器照同一個規則：同一個 retry key 只收一次。LINE 的 retry key 只在 24 小時內有效
- 每送一筆寫一筆稽核紀錄（送達狀態改前改後），跟更新送達狀態在同一個交易

    python -m app.modules.intake.notify      送出全部待送的通知
"""

import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.common import audit, db
from app.common.auth import SYSTEM_AGENT, Actor
from app.common.errors import ApiError
from app.modules.intake import line, line_api
from app.modules.intake.store import store

MODULE = "intake"
MAX_ATTEMPTS = 5
NO_LINE_USER = line_api.NO_LINE_USER
# 送一筆時程式或資料庫出錯（例如寫回中斷）：last_error 寫「內部錯誤：錯誤種類」，不寫錯誤內容
INTERNAL_ERROR = "內部錯誤"
# 送出通知的防重複送出：同一個 key 只能用在「送出通知」（用在別的請求回 409，跟 case_state 一樣）
_FINGERPRINT = hashlib.sha256(json.dumps({"operation": "intake_dispatch_notifications"}).encode("utf-8")).hexdigest()


def dispatch(actor: Actor = SYSTEM_AGENT, limit: int = 50) -> list[dict[str, str]]:
    """送出待送（queued）和可以重試（failed、還沒試滿）的通知，舊的先送。回傳每一筆的結果。"""
    request_id = str(uuid4())
    with db.connect() as conn:
        ids = [row[0] for row in conn.execute(
            "SELECT notification_id::text FROM notifications "
            "WHERE delivery_status IN ('queued', 'failed') AND attempts < %s AND last_error IS DISTINCT FROM %s "
            "ORDER BY created_at LIMIT %s", (MAX_ATTEMPTS, NO_LINE_USER, limit))]
    results = []
    for notification_id in ids:
        try:
            result = _send_one(notification_id, actor, request_id)
        except Exception as error:   # 一筆出錯不影響其他筆：這一筆記 failed，其餘繼續
            result = _record_failure(notification_id, actor, request_id, error)
        if result:
            results.append(result)
    return results


def _send_one(notification_id: str, actor: Actor, request_id: str) -> dict[str, str] | None:
    """送一筆。別人正在送這筆（鎖住了）、已經送到、試滿了，就跳過回 None。"""
    with db.connect() as conn, conn.transaction():
        row = conn.execute(
            "SELECT n.case_id::text, n.case_code, n.status_label, n.link, n.delivery_status, n.attempts, "
            "u.line_user_id, u.channel FROM notifications n LEFT JOIN intake_line_users u ON u.case_id = n.case_id "
            "WHERE n.notification_id = %s AND n.delivery_status <> 'sent' AND n.attempts < %s "
            "AND n.last_error IS DISTINCT FROM %s FOR UPDATE OF n SKIP LOCKED",
            (notification_id, MAX_ATTEMPTS, NO_LINE_USER)).fetchone()
        if row is None:
            return None
        case_id, case_code, label, link, before_status, attempts, line_user_id, channel = row
        retry_key = notification_id   # 每筆通知固定的 UUID，每次重試都帶同一個
        if line_user_id and channel == "line_simulator":
            delivery = _to_simulator(line_user_id, case_code, label, link, retry_key)
        else:
            delivery = line_api.notify_reporter(line_user_id, case_code, label, link, retry_key)
        sent = delivery.status == "sent"
        status, error = ("sent", None) if sent else ("failed", delivery.detail or delivery.status)
        _write_back(conn, notification_id, case_id, label, channel, before_status, attempts, status, error,
                    actor, request_id)
    return {"notification_id": notification_id, "status": status, "detail": delivery.detail or ""}


def _record_failure(notification_id: str, actor: Actor, request_id: str, error: Exception) -> dict[str, str]:
    """
    送這一筆時出錯（例如寫回資料庫中斷）：那個交易已經整個復原，另外開一個交易記 failed、attempts 加一。
    LINE 可能已經收下了，下次重試帶同一個 retry key，LINE 會擋掉重複。
    連這一步都記不起來（例如資料庫連不上）：只在結果裡回報失敗，通知留在原本的狀態，下次照樣重試。
    """
    reason = f"{INTERNAL_ERROR}：{type(error).__name__}"
    try:
        with db.connect() as conn, conn.transaction():
            row = conn.execute(
                "SELECT n.case_id::text, n.status_label, u.channel, n.delivery_status, n.attempts FROM notifications n "
                "LEFT JOIN intake_line_users u ON u.case_id = n.case_id "
                "WHERE n.notification_id = %s AND n.delivery_status <> 'sent' FOR UPDATE OF n SKIP LOCKED",
                (notification_id,)).fetchone()
            if row is not None:
                case_id, label, channel, before_status, attempts = row
                _write_back(conn, notification_id, case_id, label, channel, before_status, attempts, "failed", reason,
                            actor, request_id)
    except Exception:   # 記不起來就只回報這一筆失敗，不讓整批中斷
        pass
    return {"notification_id": notification_id, "status": "failed", "detail": reason}


def _write_back(conn, notification_id: str, case_id: str, label: str, channel: str | None, before_status: str,
                attempts: int, status: str, error: str | None, actor: Actor, request_id: str) -> None:
    """更新送達狀態、attempts 加一，寫一筆稽核紀錄（不含 LINE 使用者識別值），在呼叫端的交易裡。"""
    conn.execute("SELECT 1 FROM cases WHERE case_id = %s FOR UPDATE", (case_id,))   # 寫稽核紀錄前先鎖案件
    conn.execute("UPDATE notifications SET delivery_status = %s, attempts = attempts + 1, last_error = %s, "
                 "updated_at = now() WHERE notification_id = %s", (status, error, notification_id))
    audit.append(conn, MODULE, audit.new_event(
        case_id, "send_notification", actor, {"delivery_status": before_status, "attempts": attempts},
        {"delivery_status": status, "attempts": attempts + 1, "last_error": error}, request_id,
        details={"notification_id": notification_id, "status_label": label, "channel": channel or "internal_web"}))


def _to_simulator(line_user_id: str, case_code: str, label: str, link: str, retry_key: str) -> line_api.Delivery:
    """放進本機模擬器的收件匣（不打真的 LINE）。跟 LINE 一樣：同一個 retry key 只收一次。"""
    with store.memory_lock:
        if any(item.get("retry_key") == retry_key for item in store.simulator_outbox):
            return line_api.Delivery("sent", line_api.ALREADY_ACCEPTED)
        store.simulator_outbox.append({
            "user": line.user_tag(line_user_id),
            "text": line.build_notification(case_code, label, link)[0]["text"],
            "link": link,   # 站內路徑：模擬器頁直接連到本機的報修頁
            "retry_key": retry_key,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    return line_api.Delivery("sent", "simulator")


def summarize(results: list[dict[str, str]]) -> dict[str, Any]:
    return {"sent": sum(r["status"] == "sent" for r in results),
            "failed": sum(r["status"] == "failed" for r in results), "results": results}


def dispatch_once(actor: Actor, idempotency_key: str | None) -> dict[str, Any]:
    """
    給 API 用：有 Idempotency-Key 就先在共用的 idempotency_keys 佔住（跟 case_state 同一套，docs/06 第 5.1 節），
    同一個人用同一個 key 重送回傳第一次的結果、不會再送；同一個 key 用在別的請求回 409。沒給 key 就直接送。
    """
    if not idempotency_key:
        return summarize(dispatch(actor))
    with db.connect() as conn, conn.transaction():
        claimed = conn.execute("INSERT INTO idempotency_keys (actor_id, idempotency_key, fingerprint) "
                               "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING 1",
                               (actor.actor_id, idempotency_key, _FINGERPRINT)).fetchone()
        if not claimed:
            saved = conn.execute("SELECT fingerprint, response FROM idempotency_keys "
                                 "WHERE actor_id = %s AND idempotency_key = %s",
                                 (actor.actor_id, idempotency_key)).fetchone()
            if saved[0] != _FINGERPRINT:
                raise ApiError(409, "IDEMPOTENCY_KEY_REUSED", "這個 Idempotency-Key 已經用在不同的請求上", module=MODULE)
            return saved[1]
        data = summarize(dispatch(actor))   # 每一筆在自己的交易裡送（SKIP LOCKED）；這個交易只管 key
        conn.execute("UPDATE idempotency_keys SET status_code = 200, response = %s "
                     "WHERE actor_id = %s AND idempotency_key = %s", (Jsonb(data), actor.actor_id, idempotency_key))
        return data


if __name__ == "__main__":
    summary = summarize(dispatch())
    print(f"送出 {summary['sent']} 筆，失敗 {summary['failed']} 筆")
