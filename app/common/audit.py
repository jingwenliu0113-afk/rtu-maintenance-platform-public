"""
共用稽核紀錄（docs/06 第 3 節：所有寫入、狀態轉移、人工核准都要寫 audit log；組長負責）

- audit_logs 只能新增：資料庫的 trigger 擋下修改和刪除。
- 同一個案件的紀錄串成一條雜湊鏈：每一筆記下前一筆的雜湊值（previous_hash），
  內容改了任何一個字、或是抽掉中間一筆，都檢查得出來。
- 五個模組寫進同一條鏈，所以一律用這裡寫入，算法才會一樣：

      from app.common import audit

      with db.connect() as conn, conn.transaction():
          conn.execute("SELECT 1 FROM cases WHERE case_id = %s FOR UPDATE", (case_id,))  # 先鎖住案件
          ...  # 改你自己的資料
          event = audit.new_event(case_id, "你的動作", actor, before, after, request_id, 你自己的欄位=...)
          audit.append(conn, "你的模組代號", event)

  資料和稽核紀錄要在同一個交易裡：要嘛都成功，要嘛都不算。
"""

import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from app.common import db
from app.common.auth import Actor


def new_event(case_id: str, action: str, actor: Actor, before: Any, after: Any, request_id: str,
              **extra: Any) -> dict[str, Any]:
    """
    一筆稽核紀錄的基本欄位（docs/05 第 5.6 節、docs/06 第 3 節）。模組自己的欄位用 extra 加上去。
    - correlation_id：先跟 request_id 一樣；之後整條流程串起來時，改成整條流程共用的 ID
    - evidence_versions、model_version、index_version：有用到證據、模型、知識庫索引時填上
    - fallback_used：有沒有改用固定規則／模板
    """
    return {
        "audit_event_id": str(uuid4()),
        "case_id": case_id,
        "action": action,
        "actor_id": actor.actor_id,
        "role": actor.role,
        "before": before,
        "after": after,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "request_id": request_id,
        "correlation_id": request_id,
        "evidence_versions": [],
        "model_version": None,
        "index_version": None,
        "fallback_used": False,
        **extra,
    }


def event_hash(event: dict[str, Any]) -> str:
    """一筆紀錄的「指紋」：內容改了任何一個字，指紋就不一樣。"""
    content = {key: value for key, value in event.items() if key != "event_hash"}
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def append(conn: psycopg.Connection, module: str, event: dict[str, Any]) -> dict[str, Any]:
    """
    把一筆紀錄接在同一個案件的上一筆後面，回傳加上 previous_hash、event_hash 的紀錄。
    呼叫前要先鎖住那個案件（SELECT ... FROM cases WHERE case_id = ... FOR UPDATE），同時寫入時順序才不會亂。
    """
    previous = conn.execute(
        "SELECT event_hash FROM audit_logs WHERE case_id = %s ORDER BY sequence_no DESC LIMIT 1",
        (event["case_id"],)).fetchone()
    event = {**event, "previous_hash": previous[0] if previous else None}
    event["event_hash"] = event_hash(event)
    conn.execute(
        "INSERT INTO audit_logs (audit_event_id, case_id, module, action, actor_id, role, before, after, "
        "request_id, correlation_id, data, previous_hash, event_hash) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (event["audit_event_id"], event["case_id"], module, event["action"], event["actor_id"], event["role"],
         Jsonb(event["before"]), Jsonb(event["after"]), event["request_id"], event.get("correlation_id"),
         Jsonb(event), event["previous_hash"], event["event_hash"]))
    return event


def list_for_case(case_id: str) -> list[dict[str, Any]]:
    """一個案件的全部稽核紀錄（不分模組，照寫入的順序）。"""
    with db.connect() as conn:
        rows = conn.execute("SELECT data FROM audit_logs WHERE case_id = %s ORDER BY sequence_no", (case_id,))
        return [row[0] for row in rows]


def list_with_module(case_id: str) -> list[tuple[str, dict[str, Any]]]:
    """跟 list_for_case 一樣，另外附上是哪個模組寫的（整合頁的時間線用）。紀錄本身不動，防竄改檢查照樣能用。"""
    with db.connect() as conn:
        rows = conn.execute("SELECT module, data FROM audit_logs WHERE case_id = %s ORDER BY sequence_no", (case_id,))
        return [(row[0], row[1]) for row in rows]


def verify_chain(events: list[dict[str, Any]]) -> bool:
    """檢查一串紀錄有沒有被偷改：每一筆的指紋要對，而且要接得上前一筆。"""
    previous_hash = None
    for event in events:
        if event.get("previous_hash") != previous_hash or event.get("event_hash") != event_hash(event):
            return False
        previous_hash = event["event_hash"]
    return True
