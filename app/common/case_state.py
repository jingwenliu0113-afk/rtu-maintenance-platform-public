"""
改案件狀態的共用介面（docs/06 第 4 節：禁止直接更新 cases.state；共用，組長）

誰在什麼狀態可以做什麼，是 M5 擁有的規則（docs/06 第 2.1 節），寫在 app/modules/work_order/state_machine.py；
這裡照那份規則改狀態，並留下紀錄。M1 的 3 個動作：

| 動作 | 狀態 | 誰可以做 | 要附上的 |
|---|---|---|---|
| submit_intake 送出報修 | INTAKE_DRAFT → PENDING_ANALYSIS | 報修者本人 | |
| mark_information_missing 標記缺少資料 | INTAKE_DRAFT → NEEDS_INFORMATION | 報修者本人 | missing_fields：缺哪些欄位 |
| supply_information 補交資料 | NEEDS_INFORMATION → INTAKE_DRAFT | 報修者本人 | |

用法（M1 的 API 裡）：

    from app.common import case_state

    result = case_state.transition(case_id, "submit_intake", actor, request_id,
                                   module="intake", idempotency_key=idempotency_key)

一次做完，而且在同一個交易裡：鎖住案件 → 照規則檢查 → 改狀態 → 記一筆狀態歷程 → 寫稽核紀錄。
- 回傳 {"case_id", "action", "from_state", "to_state", "audit_event_id", "saved"}
- 同一個人用同一個 Idempotency-Key 重送：回傳第一次的結果，不會再改一次（docs/06 第 5.1 節）；同一個 key 換了內容回 409
- 不行的話 raise ApiError，案件狀態不變：
  - 404：找不到案件，或報修者動的不是自己的案件（兩種一模一樣，不透露案件存不存在）
  - 403：角色不對；409：現在的狀態不能做這個動作；400：少了要附上的欄位
- 被規則擋下的（403、404 不是自己的案件、409）另外留一筆安全紀錄：誰想做什麼、為什麼被擋
- 要跟自己的資料一起存（例如補交資料時存新的報修內容），把存資料的函式傳給 save：
  規則檢查通過後，在同一個交易裡執行；save 出錯，狀態和資料都不會改。save 回傳的東西放在結果的 saved（要能轉成 JSON）。

M5 工單的動作（核准、指派……）不能走這裡，要用 M5 的 API（工單的版本檢查、核准前檢查都在那裡）。
"""

import hashlib
import json
from typing import Any, Callable, get_args
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from app.common import audit, db
from app.common.auth import Actor
from app.common.errors import ApiError
from app.common.schemas import CaseState, ModuleName
from app.modules.work_order.state_machine import INTAKE_ACTIONS, check_action

# 動作一定要附上的欄位（docs/06 第 4 節：M1 判定必填資料不足時，要列出缺漏欄位）
REQUIRED_DETAILS = {"mark_information_missing": "missing_fields"}


class _Rejected(Exception):
    """規則擋下了這個動作：交易復原後，另外留一筆安全紀錄。"""

    def __init__(self, error: ApiError, reason: str) -> None:
        super().__init__(error.message)
        self.error, self.reason = error, reason


def _not_found(module: ModuleName) -> ApiError:
    return ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=module)


def _is_name_list(value: Any) -> bool:
    """至少一個、而且每個都不是空白的欄位名稱。"""
    return isinstance(value, list) and bool(value) and all(isinstance(name, str) and name.strip() for name in value)


def write_transition(conn: psycopg.Connection, case_id: str, from_state: CaseState, to_state: CaseState,
                     action: str, actor: Actor, request_id: str) -> None:
    """
    改案件狀態，並記一筆狀態歷程。整個平台只有這裡寫 cases.state。
    呼叫前要先鎖住案件、照規則檢查過：transition() 和 M5 的工單流程（store.py）會做，其他程式不要直接呼叫。
    """
    conn.execute("UPDATE cases SET state = %s, updated_at = now() WHERE case_id = %s", (to_state, case_id))
    conn.execute(
        "INSERT INTO state_transitions (transition_id, case_id, from_state, to_state, action, actor_id, role, request_id) "
        "VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, %s, %s)",
        (case_id, from_state, to_state, action, actor.actor_id, actor.role, request_id))


def _apply(conn: psycopg.Connection, case_id: str, action: str, actor: Actor, request_id: str, module: ModuleName,
           save: Callable[[psycopg.Connection], Any] | None, details: dict[str, Any]) -> dict[str, Any]:
    """在呼叫端的交易裡：鎖住案件 → 照規則檢查 → save → 改狀態、記狀態歷程 → 寫稽核紀錄。"""
    row = conn.execute("SELECT state, reporter_id FROM cases WHERE case_id = %s FOR UPDATE", (case_id,)).fetchone()
    if row is None:
        raise _not_found(module)
    state, reporter_id = row
    try:
        next_state = check_action(state, action, actor, reporter_id=reporter_id)
    except ApiError as error:
        if error.status_code == 404:  # 報修者動的不是自己的案件：回的錯誤跟找不到案件一模一樣
            raise _Rejected(_not_found(module), "NOT_CASE_REPORTER") from None
        raise _Rejected(ApiError(error.status_code, error.code, error.message, module=module,
                                 details=error.details), error.code) from None

    required = REQUIRED_DETAILS.get(action)
    if required and not _is_name_list(details.get(required)):
        raise ApiError(400, "INVALID_REQUEST", "這個動作有必填欄位沒填", module=module,
                       details={"fields": [{"field": required, "problem": "missing"}]})

    saved = save(conn) if save else None
    write_transition(conn, case_id, state, next_state, action, actor, request_id)
    event = audit.new_event(case_id, action, actor, {"case_state": state}, {"case_state": next_state}, request_id,
                            details=details)
    event = audit.append(conn, module, event)
    result = {"case_id": case_id, "action": action, "from_state": state, "to_state": next_state,
              "audit_event_id": event["audit_event_id"], "saved": saved}
    # 轉成 JSON 再轉回來：第一次的回傳跟重送時從資料庫拿出來的一模一樣
    return json.loads(json.dumps(result, ensure_ascii=False, default=str))


def _write_rejection(case_id: str, action: str, actor: Actor, request_id: str, module: ModuleName,
                     reason: str) -> None:
    """另外開一個交易，在那個案件的稽核紀錄留下「誰想做什麼、為什麼被擋」；案件狀態不變。"""
    with db.connect() as conn, conn.transaction():
        state = conn.execute("SELECT state FROM cases WHERE case_id = %s FOR UPDATE", (case_id,)).fetchone()[0]
        snapshot = {"case_state": state}
        event = audit.new_event(case_id, "security_rejection", actor, snapshot, snapshot, request_id,
                                attempted_action=action, reason=reason)
        audit.append(conn, module, event)


def transition(case_id: str, action: str, actor: Actor, request_id: str, *, module: ModuleName,
               idempotency_key: str, save: Callable[[psycopg.Connection], Any] | None = None,
               **details: Any) -> dict[str, Any]:
    """改案件狀態（用法見最上面的說明）。details 會寫進稽核紀錄，例如 missing_fields=["asset_id"]。"""
    if action not in INTAKE_ACTIONS:
        raise ValueError(f"{action} 不能用 case_state 改；M5 工單的動作要用 M5 的 API")
    if module not in get_args(ModuleName):
        raise ValueError(f"不認得的模組代號：{module}")
    try:
        case_id = str(UUID(str(case_id)))
    except ValueError:
        raise _not_found(module) from None

    request = {"operation": "case_transition", "case_id": case_id, "action": action, "details": details}
    fingerprint = hashlib.sha256(
        json.dumps(request, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
    try:
        with db.connect() as conn, conn.transaction():
            # 先「佔住」這個 key；別人正在用同一個 key 的話，會在這裡等它做完（跟 M5 的防重複送出一樣）
            claimed = conn.execute(
                "INSERT INTO idempotency_keys (actor_id, idempotency_key, fingerprint) VALUES (%s, %s, %s) "
                "ON CONFLICT DO NOTHING RETURNING 1", (actor.actor_id, idempotency_key, fingerprint)).fetchone()
            if not claimed:
                saved = conn.execute(
                    "SELECT fingerprint, response FROM idempotency_keys WHERE actor_id = %s AND idempotency_key = %s",
                    (actor.actor_id, idempotency_key)).fetchone()
                if saved[0] != fingerprint:
                    raise ApiError(409, "IDEMPOTENCY_KEY_REUSED", "這個 Idempotency-Key 已經用在不同的請求上",
                                   module=module)
                return saved[1]

            result = _apply(conn, case_id, action, actor, request_id, module, save, details)
            conn.execute("UPDATE idempotency_keys SET status_code = 200, response = %s "
                         "WHERE actor_id = %s AND idempotency_key = %s",
                         (Jsonb(result), actor.actor_id, idempotency_key))
            return result
    except _Rejected as rejected:
        _write_rejection(case_id, action, actor, request_id, module, rejected.reason)
        raise rejected.error from None
