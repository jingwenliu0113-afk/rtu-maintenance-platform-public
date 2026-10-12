"""
M5 工單流程 — 資料與稽核紀錄（第 3 步起存在共用的 PostgreSQL，docs/06 第 6 節）

用到的資料表：
- cases：案件的流程狀態只有這一份（docs/05 第 4.1 節），工單不另外存一套狀態
- decision_suggestions：規則版（之後是 AI）產生的建議，原樣保留
- work_orders：一個案件只有一張，資料庫的 UNIQUE 直接擋下第二張
- state_transitions：每一次狀態改變
- audit_logs：稽核紀錄，只能新增；同一個案件的紀錄串成雜湊鏈，偷改會被發現（寫法在 app/common/audit.py）
- idempotency_keys：防重複送出；同一個人用同一個 key 重送，回傳第一次的結果
- notifications：報修者看得到的狀態變了，放一筆待送的 LINE 通知，由 M1 發送（第 8 步，寫法在 notifications.py）

每個會改資料的操作，都在同一個交易（transaction）裡完成：改狀態、改工單、寫稽核紀錄、記住結果；
任何一步失敗就全部復原，不會出現「狀態改了但沒有紀錄」。
兩個請求同時改同一個案件時，資料庫會讓它們排隊（先鎖住案件那一列），一次只做一個。
被狀態機或版本檢查擋下的操作，交易會復原，再另外開一個交易留下安全紀錄。
"""

import copy
import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from app.common import audit, case_state, db
from app.common.auth import DEMO_ACCOUNTS, Actor
from app.common.errors import ApiError
from app.common.schemas import CaseState
from app.modules.work_order import notifications, upstream
from app.modules.work_order.state_machine import MODULE, check_action

# 看得到工單的角色；其中技師只看得到指派給自己的
READ_ROLES = frozenset({"supervisor", "auditor", "technician"})
# 看得到稽核紀錄的角色
AUDIT_READ_ROLES = frozenset({"supervisor", "auditor"})
# 工單草稿的內容欄位；主管可以修改的是 EDITABLE_FIELDS（docs/05 第 5.4 節），警告不能被改掉
DRAFT_FIELDS = ("decision_suggestion_id", "title", "priority", "description", "recommended_actions", "safety_notes",
                "warnings", "warning_codes")
EDITABLE_FIELDS = ("title", "priority", "description", "recommended_actions", "safety_notes")
# 各動作一定要填的欄位（docs/05 第 5.5 節）
REQUIRED_FIELDS = {
    "request_more_information": ("note",),
    "reject": ("note",),
    "return_to_work": ("note",),
    "assign": ("assignee_id",),
    "submit_for_verification": ("completion",),
    "verify_and_close": ("note", "verification_checklist"),
}
# work_orders 表上獨立的欄位；其他內容放在 data（JSONB）
WORK_ORDER_COLUMNS = ("work_order_id", "case_id", "version", "created_by")


# ---------- 小工具 ----------

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _uuid(value: str, code: str, message: str) -> str:
    """ID 一律是 UUID；格式不對就當作找不到（404），不讓資料庫出錯。"""
    try:
        return str(UUID(str(value)))
    except ValueError:
        raise ApiError(404, code, message, module=MODULE) from None


def _case_not_found() -> ApiError:
    return ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=MODULE)


def _work_order_not_found() -> ApiError:
    return ApiError(404, "WORK_ORDER_NOT_FOUND", "找不到這張工單", module=MODULE)


def _fingerprint(request: dict[str, Any]) -> str:
    """請求內容的「指紋」：同一個 Idempotency-Key 如果換了內容，指紋就不一樣。"""
    return hashlib.sha256(json.dumps(request, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


# ---------- 案件 ----------

def set_case_state(case_id: str, state: CaseState) -> None:
    """設定案件狀態（沒有就新增）。現在先用它模擬 M1 把案件送過來；之後由 M1 自己寫 cases 表。"""
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO cases (case_id, state) VALUES (%s, %s) "
            "ON CONFLICT (case_id) DO UPDATE SET state = EXCLUDED.state, updated_at = now()",
            (_uuid(case_id, "CASE_NOT_FOUND", "找不到這個案件"), state))


def _case_state(conn: psycopg.Connection, case_id: str, lock: bool = False) -> CaseState:
    """讀案件狀態；lock=True 時鎖住這個案件，讓同時進來的請求排隊。"""
    case_id = _uuid(case_id, "CASE_NOT_FOUND", "找不到這個案件")
    row = conn.execute("SELECT state FROM cases WHERE case_id = %s" + (" FOR UPDATE" if lock else ""),
                       (case_id,)).fetchone()
    if row is None:
        raise _case_not_found()
    return row[0]


def require_case(case_id: str) -> CaseState:
    """回傳案件目前的狀態；找不到案件回 404。"""
    with db.connect() as conn:
        return _case_state(conn, case_id)


def _set_state(conn: psycopg.Connection, case_id: str, before: CaseState, after: CaseState,
               action: str, actor: Actor, request_id: str) -> None:
    """
    改狀態、記一筆狀態歷程：跟 M1 用同一個共用函式（整個平台只有那裡寫 cases.state）。
    報修者看得到的狀態變了，就在同一個交易裡放一筆待送的 LINE 通知（notifications.py）。
    """
    case_state.write_transition(conn, case_id, before, after, action, actor, request_id)
    notifications.queue(conn, case_id, after)


# ---------- 稽核紀錄（寫法在共用的 app/common/audit.py：五個模組寫進同一條雜湊鏈） ----------

def _record(conn: psycopg.Connection, case_id: str, work_order: dict[str, Any] | None, action: str, actor: Actor,
            before: dict[str, Any], after: dict[str, Any], request_id: str,
            evidence_refs: list[dict[str, Any]] | None = None, **extra: Any) -> dict[str, Any]:
    """
    寫一筆稽核紀錄，接在同一個案件的上一筆後面（雜湊鏈）。呼叫前要先鎖住案件，順序才不會亂。
    model_version 第 7 步由 AI 產生草稿時填上；index_version 第 8 步接上 M4 後填上。
    """
    if evidence_refs is None:
        evidence_refs = work_order["evidence_refs"] if work_order else []
    event = audit.new_event(
        case_id, action, actor, before, after, request_id,
        work_order_id=work_order["work_order_id"] if work_order else None,
        evidence_versions=sorted({ref["version"] for ref in evidence_refs if ref.get("version")}),
        **extra,
    )
    return audit.append(conn, MODULE, event)


def verify_audit_chain(events: list[dict[str, Any]]) -> bool:
    """檢查一串稽核紀錄有沒有被偷改：每一筆的指紋要對，而且要接得上前一筆。"""
    return audit.verify_chain(events)


# ---------- 工單 ----------

def _row_to_work_order(row: tuple) -> dict[str, Any]:
    work_order_id, case_id, version, created_by, data = row
    return {"work_order_id": str(work_order_id), "case_id": str(case_id), "version": version,
            "created_by": created_by, **data}


def _load_work_order(conn: psycopg.Connection, where: str, value: str, lock: bool = False) -> dict[str, Any] | None:
    row = conn.execute(
        f"SELECT work_order_id, case_id, version, created_by, data FROM work_orders WHERE {where} = %s"
        + (" FOR UPDATE" if lock else ""), (value,)).fetchone()
    return _row_to_work_order(row) if row else None


def _save_work_order(conn: psycopg.Connection, work_order: dict[str, Any], insert: bool) -> None:
    data = {key: value for key, value in work_order.items() if key not in WORK_ORDER_COLUMNS}
    if insert:
        conn.execute("INSERT INTO work_orders (work_order_id, case_id, version, created_by, data) "
                     "VALUES (%s, %s, %s, %s, %s)",
                     (work_order["work_order_id"], work_order["case_id"], work_order["version"],
                      work_order["created_by"], Jsonb(data)))
    else:
        conn.execute("UPDATE work_orders SET version = %s, data = %s, updated_at = now() WHERE work_order_id = %s",
                     (work_order["version"], Jsonb(data), work_order["work_order_id"]))


def _lock_work_order(conn: psycopg.Connection, work_order_id: str) -> tuple[dict[str, Any], CaseState]:
    """鎖住工單所屬的案件，再鎖住工單（順序固定，兩個請求才不會互相卡住）。回傳 (工單, 案件狀態)。"""
    work_order_id = _uuid(work_order_id, "WORK_ORDER_NOT_FOUND", "找不到這張工單")
    found = _load_work_order(conn, "work_order_id", work_order_id)
    if found is None:
        raise _work_order_not_found()
    state = _case_state(conn, found["case_id"], lock=True)
    return _load_work_order(conn, "work_order_id", work_order_id, lock=True), state


def _snapshot(state: CaseState, work_order: dict[str, Any] | None) -> dict[str, Any]:
    """稽核紀錄裡的「修改前／修改後」。"""
    return {
        "case_state": state,
        "version": work_order["version"] if work_order else 0,
        "assignee_id": work_order["assignee_id"] if work_order else None,
    }


def _view(work_order: dict[str, Any], state: CaseState) -> dict[str, Any]:
    """回給 API 的工單內容（複製一份）；狀態一律從案件取，因為狀態只有一份。"""
    return {**copy.deepcopy(work_order), "case_state": state}


def _current_refs(work_order: dict[str, Any]) -> list[dict[str, Any]]:
    """目前這版草稿用的證據引用；這個欄位加上之前建的工單沒有，就用全部的引用。"""
    return work_order.get("current_evidence_refs", work_order["evidence_refs"])


def _ref_key(ref: dict[str, Any]) -> tuple:
    return ref.get("type"), ref.get("record_type"), ref.get("id"), ref.get("version")


def _draft_snapshot(work_order: dict[str, Any]) -> dict[str, Any]:
    return {"version": work_order["version"], **{name: copy.deepcopy(work_order[name]) for name in DRAFT_FIELDS},
            "current_evidence_refs": copy.deepcopy(_current_refs(work_order))}


# ---------- 被擋下的操作 ----------

class _Rejected(Exception):
    """狀態機或版本檢查擋下了這個操作：交易復原後，要另外留一筆安全紀錄。"""

    def __init__(self, error: ApiError, case_id: str, work_order: dict[str, Any] | None, action: str, actor: Actor,
                 request_id: str, reason: str | None = None) -> None:
        super().__init__(error.message)
        self.error, self.case_id, self.work_order = error, case_id, work_order
        self.action, self.actor, self.request_id = action, actor, request_id
        self.reason = reason or error.code  # 寫進安全紀錄的原因（不一定跟回給使用者的錯誤代碼一樣）


def _check(case_id: str, state: CaseState, work_order: dict[str, Any] | None, action: str, actor: Actor,
           request_id: str) -> CaseState:
    """過狀態機（403／409）；被擋下時丟出 _Rejected。"""
    try:
        return check_action(state, action, actor, assignee_id=work_order["assignee_id"] if work_order else None)
    except ApiError as error:
        raise _Rejected(error, case_id, work_order, action, actor, request_id) from None


def _check_version(case_id: str, work_order: dict[str, Any], action: str, actor: Actor,
                   expected_version: int, request_id: str) -> None:
    """版本不對代表別人剛改過：回 409，不能蓋掉別人的修改。"""
    if expected_version != work_order["version"]:
        error = ApiError(409, "VERSION_CONFLICT", "工單已經被別人改過，請重新整理後再操作", module=MODULE,
                         details={"expected_version": expected_version, "current_version": work_order["version"]})
        raise _Rejected(error, case_id, work_order, action, actor, request_id)


def _check_records(case_id: str, refs: list[dict[str, Any]], work_order: dict[str, Any] | None, action: str,
                   actor: Actor, request_id: str) -> None:
    """
    引用的上游紀錄都要查得到、而且屬於這個案件（docs/06 第 5.2 節；M5-SEC-020，組長 9/26 決定的解讀）：
    建立草稿時檢查這次帶來的引用，核准前再檢查一次工單上全部的引用。
    查不到、或屬於別的案件，一律回 404（兩種一模一樣，不透露那筆紀錄在哪個案件），並留安全紀錄。
    查得到的紀錄：測試和展示登記在 upstream 的，加上 M1、M3、M4 存在共用資料表的。
    """
    for ref in refs:
        if ref.get("type") != "record":
            continue
        owner = upstream.case_of(ref.get("record_type", ""), ref["id"])
        if owner is None or not upstream.same_case(owner, case_id):
            error = ApiError(404, "RECORD_NOT_FOUND", "找不到這筆上游紀錄", module=MODULE,
                             details={"record_type": ref.get("record_type")})
            raise _Rejected(error, case_id, work_order, action, actor, request_id,
                            reason="EVIDENCE_NOT_FOUND" if owner is None else "EVIDENCE_FROM_ANOTHER_CASE")


# 引用的紀錄過期時回的錯誤（409）：錯誤碼、訊息
OUTDATED = {
    "intake": ("INTAKE_OUTDATED", "報修資料在這份建議之後又補交或更新過，請重新產生建議"),
    "evidence": ("EVIDENCE_OUTDATED", "照片在這份建議之後又重新辨識或覆核過，請重新產生建議"),
}


def _check_record_versions(conn: psycopg.Connection, case_id: str, refs: list[dict[str, Any]],
                           work_order: dict[str, Any] | None, action: str, actor: Actor, request_id: str) -> None:
    """
    會改版的上游紀錄（M1 報修資料、M2 照片）要跟引用的版本一樣（組長 10/12 審、複查 #86）：
    建議之後報修者補交、再送出，或照片重新辨識、覆核過，建議根據的內容可能已經不對，
    建草稿、核准都擋下來（409 INTAKE_OUTDATED／EVIDENCE_OUTDATED，安全紀錄的 reason 也是這個錯誤碼），請重新產生建議。
    在這個交易裡讀並鎖住現在的版本，檢查完到交易結束前 M1、M2 改不了。
    """
    for ref in refs:
        if ref.get("type") != "record" or ref.get("record_type") not in upstream.MUTABLE:
            continue
        current = upstream.locked_version(conn, ref["record_type"], ref["id"])
        if current != ref.get("version"):
            code, message = OUTDATED[ref["record_type"]]
            error = ApiError(409, code, message, module=MODULE,
                             details={"record_type": ref["record_type"], "cited_version": ref.get("version"),
                                      "current_version": current})
            raise _Rejected(error, case_id, work_order, action, actor, request_id, reason=code)


def _write_rejection(rejected: _Rejected) -> None:
    """另外開一個交易，留下安全紀錄：狀態不變，但記下誰想做什麼、為什麼被擋（docs/05 第 10 節）。"""
    with db.connect() as conn, conn.transaction():
        state = _case_state(conn, rejected.case_id, lock=True)
        snapshot = _snapshot(state, rejected.work_order)
        _record(conn, rejected.case_id, rejected.work_order, "security_rejection", rejected.actor,
                snapshot, snapshot, rejected.request_id,
                attempted_action=rejected.action, reason=rejected.reason)


def _missing_field_error(names: list[str], problem: str, message: str) -> ApiError:
    return ApiError(400, "INVALID_REQUEST", message, module=MODULE,
                    details={"fields": [{"field": f"body.{name}", "problem": problem} for name in names]})


# ---------- 防重複送出 ----------

def _mutate(actor: Actor, idempotency_key: str, request: dict[str, Any],
            operation: Callable[[psycopg.Connection], tuple[int, dict[str, Any], dict[str, Any]]]
            ) -> dict[str, Any]:
    """
    執行一個會改資料的操作，整個放在同一個交易裡，回傳 {"status_code", "work_order", "event"}。
    同一個人用同一個 Idempotency-Key 重送：直接回傳第一次的結果，不會再做一次。
    """
    fingerprint = _fingerprint(request)
    try:
        with db.connect() as conn, conn.transaction():
            # 先「佔住」這個 key；別人正在用同一個 key 的話，會在這裡等它做完
            claimed = conn.execute(
                "INSERT INTO idempotency_keys (actor_id, idempotency_key, fingerprint) VALUES (%s, %s, %s) "
                "ON CONFLICT DO NOTHING RETURNING 1", (actor.actor_id, idempotency_key, fingerprint)).fetchone()
            if not claimed:
                saved = conn.execute(
                    "SELECT fingerprint, response FROM idempotency_keys WHERE actor_id = %s AND idempotency_key = %s",
                    (actor.actor_id, idempotency_key)).fetchone()
                if saved[0] != fingerprint:
                    raise ApiError(409, "IDEMPOTENCY_KEY_REUSED", "這個 Idempotency-Key 已經用在不同的請求上",
                                   module=MODULE)
                return saved[1]

            status_code, work_order, event = operation(conn)
            result = {"status_code": status_code, "work_order": work_order, "event": event}
            conn.execute("UPDATE idempotency_keys SET status_code = %s, response = %s "
                         "WHERE actor_id = %s AND idempotency_key = %s",
                         (status_code, Jsonb(result), actor.actor_id, idempotency_key))
            return result
    except _Rejected as rejected:
        _write_rejection(rejected)
        raise rejected.error from None
    except psycopg.errors.UniqueViolation:
        # 萬一兩個請求同時通過了檢查，資料庫的 UNIQUE 也會擋下第二張工單（docs/05 第 5.3 節）
        raise ApiError(409, "CONFLICT", "這個案件已經有工單了", module=MODULE) from None


# ---------- 決策建議 ----------

def save_suggestion(case_id: str, suggestion: dict[str, Any], evidence_refs: list[dict[str, Any]],
                    model_version: str, actor: Actor, request_id: str) -> dict[str, Any]:
    """保留一份決策建議（原樣，不可修改），並記一筆稽核紀錄。建議不會改案件狀態。"""
    with db.connect() as conn, conn.transaction():
        state = _case_state(conn, case_id, lock=True)
        case_id = _uuid(case_id, "CASE_NOT_FOUND", "找不到這個案件")
        record = {
            "decision_suggestion_id": str(uuid4()),
            "case_id": case_id,
            **copy.deepcopy(suggestion),
            "evidence_refs": copy.deepcopy(evidence_refs),
            "model_version": model_version,
            "created_at": _now(),
        }
        conn.execute("INSERT INTO decision_suggestions (decision_suggestion_id, case_id, model_version, data) "
                     "VALUES (%s, %s, %s, %s)",
                     (record["decision_suggestion_id"], case_id, model_version, Jsonb(record)))
        work_order = _load_work_order(conn, "case_id", case_id)
        snapshot = _snapshot(state, work_order)
        _record(conn, case_id, work_order, "decision_suggestion", actor, snapshot, snapshot, request_id,
                evidence_refs=evidence_refs, model_version=model_version,
                fallback_used=bool(suggestion.get("fallback_used")), prompt_version=suggestion.get("prompt_version"),
                decision_suggestion_id=record["decision_suggestion_id"])
        return record


def get_suggestion(case_id: str, decision_suggestion_id: str) -> dict[str, Any]:
    """讀一份決策建議。找不到、或是別的案件的，都回 404（docs/06 第 5.2 節）。"""
    not_found = ApiError(404, "SUGGESTION_NOT_FOUND", "找不到這份決策建議", module=MODULE)
    try:
        suggestion_id = str(UUID(str(decision_suggestion_id)))
    except ValueError:
        raise not_found from None
    with db.connect() as conn:
        row = conn.execute("SELECT case_id, data FROM decision_suggestions WHERE decision_suggestion_id = %s",
                           (suggestion_id,)).fetchone()
    if row is None or str(row[0]) != _uuid(case_id, "CASE_NOT_FOUND", "找不到這個案件"):
        raise not_found
    return row[1]


def latest_suggestion(case_id: str, fault_analysis_id: str) -> dict[str, Any] | None:
    """這個案件引用這筆 M3 故障分析的最新一份決策建議（主管頁的 M3 交接區用）；沒有就回 None。"""
    cited = [{"record_type": "fault_analysis", "id": fault_analysis_id}]
    with db.connect() as conn:
        row = conn.execute("SELECT data FROM decision_suggestions WHERE case_id = %s AND data->'evidence_refs' @> %s "
                           "ORDER BY created_at DESC LIMIT 1",
                           (_uuid(case_id, "CASE_NOT_FOUND", "找不到這個案件"), Jsonb(cited))).fetchone()
    return row[0] if row else None


# ---------- 會改資料的操作 ----------

def create_or_update_draft(case_id: str, draft: dict[str, Any], evidence_refs: list[dict[str, Any]],
                           actor: Actor, request_id: str, idempotency_key: str,
                           origin: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    建立工單草稿，案件狀態變成「等待主管核准」：第一次回 201。
    案件已經有工單時（主管退回補件、案件補完資料回來），更新同一張、版本加一，回 200；
    最早的內容、之前每一版和證據引用都保留，只追加不刪除（同一筆紀錄的新版本也追加，舊版本留著）。
    current_evidence_refs 是目前這版草稿用的引用，每次建立、重建都換成這次的；之前每一版用的記在 draft_history。
    引用的上游紀錄查不到或屬於別的案件，回 404、留安全紀錄（docs/06 第 5.2 節）。
    origin：草稿是怎麼來的（method、model_version、fallback_used）；主管自己填的是 None。會寫進工單和稽核紀錄。
    """
    def operation(conn: psycopg.Connection) -> tuple[int, dict[str, Any], dict[str, Any]]:
        state = _case_state(conn, case_id, lock=True)
        work_order = _load_work_order(conn, "case_id", case_id, lock=True)
        before = _snapshot(state, work_order)
        next_state = _check(case_id, state, work_order, "create_draft", actor, request_id)
        _check_records(case_id, evidence_refs, work_order, "create_draft", actor, request_id)
        _check_record_versions(conn, case_id, evidence_refs, work_order, "create_draft", actor, request_id)

        created = work_order is None
        if created:
            work_order = {
                "work_order_id": str(uuid4()),
                "case_id": case_id,
                "version": 1,
                "created_by": actor.actor_id,
                **copy.deepcopy(draft),
                "evidence_refs": copy.deepcopy(evidence_refs),
                "current_evidence_refs": copy.deepcopy(evidence_refs),
                "original_output": copy.deepcopy(draft),  # 最早的內容，之後不能蓋掉
                "draft_history": [],
                "assignee_id": None,
                "completion": None,
                "verification": None,
                "notes": [],
            }
        else:
            work_order["draft_history"].append(_draft_snapshot(work_order))
            work_order.update(copy.deepcopy(draft))
            # 同一張照片重新辨識、覆核過，ID 一樣但版本不同：新版本也要記（組長 10/12 複查 #86）
            known = {_ref_key(ref) for ref in work_order["evidence_refs"]}
            work_order["evidence_refs"] += [copy.deepcopy(ref) for ref in evidence_refs if _ref_key(ref) not in known]
            work_order["current_evidence_refs"] = copy.deepcopy(evidence_refs)
            work_order["version"] += 1
        work_order["origin"] = copy.deepcopy(origin)

        _save_work_order(conn, work_order, insert=created)
        _set_state(conn, case_id, state, next_state, "create_draft", actor, request_id)
        from_suggestion = {"model_version": origin["model_version"],
                           "fallback_used": origin["fallback_used"]} if origin else {}
        event = _record(conn, case_id, work_order, "create_draft", actor, before, _snapshot(next_state, work_order),
                        request_id, **from_suggestion)
        return (201 if created else 200), _view(work_order, next_state), event

    case_id = _uuid(case_id, "CASE_NOT_FOUND", "找不到這個案件")
    request = {"operation": "create_draft", "case_id": case_id, "draft": draft, "evidence_refs": evidence_refs,
               "origin": origin}
    return _mutate(actor, idempotency_key, request, operation)


def edit_draft(work_order_id: str, expected_version: int, changes: dict[str, Any], edit_reason: str,
               actor: Actor, request_id: str, idempotency_key: str) -> dict[str, Any]:
    """主管修改待核准草稿：版本加一、狀態不變。修改前的內容留在 draft_history。"""
    def operation(conn: psycopg.Connection) -> tuple[int, dict[str, Any], dict[str, Any]]:
        work_order, state = _lock_work_order(conn, work_order_id)
        case_id = work_order["case_id"]
        before = _snapshot(state, work_order)
        _check(case_id, state, work_order, "edit_draft", actor, request_id)
        _check_version(case_id, work_order, "edit_draft", actor, expected_version, request_id)
        if not changes:
            raise _missing_field_error(list(EDITABLE_FIELDS), "no_change", "至少要修改一個欄位")

        changed_before = {name: copy.deepcopy(work_order[name]) for name in changes}
        work_order["draft_history"].append(_draft_snapshot(work_order))
        work_order.update(copy.deepcopy(changes))
        work_order["version"] += 1
        _save_work_order(conn, work_order, insert=False)
        event = _record(conn, case_id, work_order, "edit_draft", actor,
                        {**before, **changed_before}, {**_snapshot(state, work_order), **changes},
                        request_id, edit_reason=edit_reason)
        return 200, _view(work_order, state), event

    request = {"operation": "edit_draft", "work_order_id": work_order_id, "expected_version": expected_version,
               "changes": changes, "edit_reason": edit_reason}
    return _mutate(actor, idempotency_key, request, operation)


def perform_action(work_order_id: str, action: str, expected_version: int, payload: dict[str, Any],
                   actor: Actor, request_id: str, idempotency_key: str) -> dict[str, Any]:
    """
    核准、退回、指派、開始作業、送驗、結案等動作。
    檢查順序：狀態機（403／409）→ 版本（409）→ 核准時引用的紀錄都查得到、屬於這個案件（404）、
    目前這版草稿用的報修資料、照片還是引用時的版本（409 INTAKE_OUTDATED／EVIDENCE_OUTDATED；之前版本用的舊版本不算）
    → 必填欄位（400）
    → 才真的改資料。
    """
    def operation(conn: psycopg.Connection) -> tuple[int, dict[str, Any], dict[str, Any]]:
        work_order, state = _lock_work_order(conn, work_order_id)
        case_id = work_order["case_id"]
        before = _snapshot(state, work_order)
        next_state = _check(case_id, state, work_order, action, actor, request_id)
        _check_version(case_id, work_order, action, actor, expected_version, request_id)
        if action == "approve":
            _check_records(case_id, work_order["evidence_refs"], work_order, action, actor, request_id)
            _check_record_versions(conn, case_id, _current_refs(work_order), work_order, action, actor, request_id)

        missing = [name for name in REQUIRED_FIELDS.get(action, ()) if not payload.get(name)]
        if missing:
            raise _missing_field_error(missing, "missing", "這個動作有必填欄位沒填")
        if action == "assign":
            assignee = DEMO_ACCOUNTS.get(payload["assignee_id"])
            if assignee is None or assignee.role != "technician":
                raise _missing_field_error(["assignee_id"], "not_a_technician", "只能指派給技師帳號")
            work_order["assignee_id"] = assignee.actor_id
        if action == "submit_for_verification":
            work_order["completion"] = copy.deepcopy(payload["completion"])
        if action == "verify_and_close":
            work_order["verification"] = {"note": payload["note"],
                                          "checklist": copy.deepcopy(payload["verification_checklist"])}
        if payload.get("note"):
            work_order["notes"].append({"action": action, "note": payload["note"],
                                        "by": actor.actor_id, "at": _now()})

        work_order["version"] += 1
        _save_work_order(conn, work_order, insert=False)
        _set_state(conn, case_id, state, next_state, action, actor, request_id)
        event = _record(conn, case_id, work_order, action, actor, before, _snapshot(next_state, work_order),
                        request_id)
        return 200, _view(work_order, next_state), event

    request = {"operation": "action", "work_order_id": work_order_id, "action": action,
               "expected_version": expected_version, "payload": payload}
    return _mutate(actor, idempotency_key, request, operation)


# ---------- 查詢 ----------

def _require_reader(actor: Actor) -> None:
    if actor.role not in READ_ROLES:
        raise ApiError(403, "FORBIDDEN", "這個角色不能查看工單", module=MODULE)


def _visible(actor: Actor, work_order: dict[str, Any]) -> bool:
    """技師只看得到指派給自己的工單；主管和稽核看得到全部。"""
    return actor.role != "technician" or work_order["assignee_id"] == actor.actor_id


def get_work_order(work_order_id: str, actor: Actor) -> dict[str, Any]:
    _require_reader(actor)
    work_order_id = _uuid(work_order_id, "WORK_ORDER_NOT_FOUND", "找不到這張工單")
    with db.connect() as conn:
        work_order = _load_work_order(conn, "work_order_id", work_order_id)
        if work_order is None or not _visible(actor, work_order):
            raise _work_order_not_found()  # 看不到的，當作不存在
        return _view(work_order, _case_state(conn, work_order["case_id"]))


def list_case_work_orders(case_id: str, actor: Actor) -> list[dict[str, Any]]:
    _require_reader(actor)
    with db.connect() as conn:
        state = _case_state(conn, case_id)
        work_order = _load_work_order(conn, "case_id", _uuid(case_id, "CASE_NOT_FOUND", "找不到這個案件"))
        return [_view(work_order, state)] if work_order and _visible(actor, work_order) else []


def list_work_orders(actor: Actor, case_state: CaseState | None = None) -> list[dict[str, Any]]:
    _require_reader(actor)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT w.work_order_id, w.case_id, w.version, w.created_by, w.data, c.state "
            "FROM work_orders w JOIN cases c ON c.case_id = w.case_id "
            "WHERE %s::text IS NULL OR c.state = %s ORDER BY w.created_at",
            (case_state, case_state)).fetchall()
    orders = [_view(_row_to_work_order(row[:5]), row[5]) for row in rows]
    return [order for order in orders if _visible(actor, order)]


def list_audit_events(work_order_id: str, actor: Actor) -> tuple[str, list[dict[str, Any]]]:
    """一張工單所屬案件的全部稽核紀錄（照順序）。回傳 (case_id, 紀錄)。"""
    if actor.role not in AUDIT_READ_ROLES:
        raise ApiError(403, "FORBIDDEN", "只有主管和稽核可以查看稽核紀錄", module=MODULE)
    work_order_id = _uuid(work_order_id, "WORK_ORDER_NOT_FOUND", "找不到這張工單")
    with db.connect() as conn:
        work_order = _load_work_order(conn, "work_order_id", work_order_id)
        if work_order is None:
            raise _work_order_not_found()
        rows = conn.execute("SELECT data FROM audit_logs WHERE case_id = %s ORDER BY sequence_no",
                            (work_order["case_id"],)).fetchall()
    return work_order["case_id"], [row[0] for row in rows]
