"""
M5 工單流程 — 資料與稽核紀錄（第 2 步先放在記憶體；第 3 步換成共用的 PostgreSQL）

存四種東西：
- 案件狀態：案件的流程狀態只有這一份（docs/05 第 4.1 節），工單不另外存一套狀態
- 決策建議：規則版（之後是 AI）產生的建議，原樣保留，草稿用 decision_suggestion_id 引用
- 工單：一個案件只有一張（docs/05 第 5.3 節）
- 稽核紀錄：每次建議、每個動作、每次被擋下都記一筆；同一個案件的紀錄串成雜湊鏈，偷改會被發現

所有會改資料的操作，都先經過 state_machine.check_action 檢查。
伺服器重開，記憶體裡的資料就會清空。
"""

import copy
import hashlib
import json
import threading
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.common.auth import DEMO_ACCOUNTS, Actor
from app.common.errors import ApiError
from app.common.schemas import CaseState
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

_lock = threading.Lock()  # 兩個請求同時進來時，一次只讓一個改資料
_cases: dict[str, CaseState] = {}
_suggestions: dict[str, dict[str, Any]] = {}
_work_orders: dict[str, dict[str, Any]] = {}
_work_order_by_case: dict[str, str] = {}
_audit_events: list[dict[str, Any]] = []


def reset() -> None:
    """清空全部資料（測試用）。"""
    with _lock:
        _cases.clear()
        _suggestions.clear()
        _work_orders.clear()
        _work_order_by_case.clear()
        _audit_events.clear()


def set_case_state(case_id: str, state: CaseState) -> None:
    """設定案件狀態。第 2 步先用它模擬 M1 把案件送過來；之後改成共用的案件資料表。"""
    with _lock:
        _cases[case_id] = state


def require_case(case_id: str) -> CaseState:
    """回傳案件目前的狀態；找不到案件回 404。"""
    state = _cases.get(case_id)
    if state is None:
        raise ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=MODULE)
    return state


# ---------- 稽核紀錄 ----------

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash(event: dict[str, Any]) -> str:
    """一筆紀錄的「指紋」：內容改了任何一個字，指紋就不一樣。"""
    content = {key: value for key, value in event.items() if key != "event_hash"}
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _record(case_id: str, work_order: dict[str, Any] | None, action: str, actor: Actor,
            before: dict[str, Any], after: dict[str, Any], request_id: str,
            evidence_refs: list[dict[str, Any]] | None = None, **extra: Any) -> dict[str, Any]:
    """寫一筆稽核紀錄，接在同一個案件的上一筆後面（雜湊鏈）。"""
    previous = next((event for event in reversed(_audit_events) if event["case_id"] == case_id), None)
    if evidence_refs is None:
        evidence_refs = work_order["evidence_refs"] if work_order else []
    event = {
        "audit_event_id": str(uuid4()),
        "case_id": case_id,
        "work_order_id": work_order["work_order_id"] if work_order else None,
        "action": action,
        "actor_id": actor.actor_id,
        "role": actor.role,
        "before": before,
        "after": after,
        "timestamp": _now(),
        "request_id": request_id,
        "correlation_id": request_id,  # 第 8 步接上其他模組後，改成整條流程共用的 ID
        "evidence_versions": sorted({ref["version"] for ref in evidence_refs if ref.get("version")}),
        "model_version": None,  # 第 7 步由 AI 產生草稿時填上模型版本
        "index_version": None,  # 第 8 步接上 M4 後填上知識庫索引版本
        "fallback_used": False,
        **extra,
        "previous_hash": previous["event_hash"] if previous else None,
    }
    event["event_hash"] = _hash(event)
    _audit_events.append(event)
    return event


def verify_audit_chain(events: list[dict[str, Any]]) -> bool:
    """檢查一串稽核紀錄有沒有被偷改：每一筆的指紋要對，而且要接得上前一筆。"""
    previous_hash = None
    for event in events:
        if event.get("previous_hash") != previous_hash or event.get("event_hash") != _hash(event):
            return False
        previous_hash = event["event_hash"]
    return True


# ---------- 檢查 ----------

def _snapshot(case_id: str, work_order: dict[str, Any] | None) -> dict[str, Any]:
    """稽核紀錄裡的「修改前／修改後」。"""
    return {
        "case_state": _cases[case_id],
        "version": work_order["version"] if work_order else 0,
        "assignee_id": work_order["assignee_id"] if work_order else None,
    }


def _check(case_id: str, work_order: dict[str, Any] | None, action: str, actor: Actor, request_id: str) -> CaseState:
    """過狀態機；被擋下時不改任何資料，但留下一筆安全紀錄（docs/05 第 10 節），再把錯誤回給呼叫的人。"""
    try:
        return check_action(_cases[case_id], action, actor,
                            assignee_id=work_order["assignee_id"] if work_order else None)
    except ApiError as error:
        _reject(case_id, work_order, action, actor, request_id, error)
        raise


def _check_version(case_id: str, work_order: dict[str, Any], action: str, actor: Actor,
                   expected_version: int, request_id: str) -> None:
    """版本不對代表別人剛改過：回 409，不能蓋掉別人的修改。"""
    if expected_version != work_order["version"]:
        error = ApiError(409, "VERSION_CONFLICT", "工單已經被別人改過，請重新整理後再操作", module=MODULE,
                         details={"expected_version": expected_version, "current_version": work_order["version"]})
        _reject(case_id, work_order, action, actor, request_id, error)
        raise error


def _reject(case_id: str, work_order: dict[str, Any] | None, action: str, actor: Actor,
            request_id: str, error: ApiError) -> None:
    snapshot = _snapshot(case_id, work_order)
    _record(case_id, work_order, "security_rejection", actor, snapshot, snapshot, request_id,
            attempted_action=action, reason=error.code)


def _missing_field_error(names: list[str], problem: str, message: str) -> ApiError:
    return ApiError(400, "INVALID_REQUEST", message, module=MODULE,
                    details={"fields": [{"field": f"body.{name}", "problem": problem} for name in names]})


def _require_work_order(work_order_id: str) -> dict[str, Any]:
    work_order = _work_orders.get(work_order_id)
    if work_order is None:
        raise ApiError(404, "WORK_ORDER_NOT_FOUND", "找不到這張工單", module=MODULE)
    return work_order


def _view(work_order: dict[str, Any]) -> dict[str, Any]:
    """回給 API 的工單內容（複製一份）；狀態一律從案件取，因為狀態只有一份。"""
    view = copy.deepcopy(work_order)
    view["case_state"] = _cases[work_order["case_id"]]
    return view


def _draft_snapshot(work_order: dict[str, Any]) -> dict[str, Any]:
    return {"version": work_order["version"], **{name: copy.deepcopy(work_order[name]) for name in DRAFT_FIELDS}}


# ---------- 決策建議 ----------

def save_suggestion(case_id: str, suggestion: dict[str, Any], evidence_refs: list[dict[str, Any]],
                    model_version: str, actor: Actor, request_id: str) -> dict[str, Any]:
    """保留一份決策建議（原樣，不可修改），並記一筆稽核紀錄。建議不會改案件狀態。"""
    with _lock:
        require_case(case_id)
        record = {
            "decision_suggestion_id": str(uuid4()),
            "case_id": case_id,
            **copy.deepcopy(suggestion),
            "evidence_refs": copy.deepcopy(evidence_refs),
            "model_version": model_version,
            "created_at": _now(),
        }
        _suggestions[record["decision_suggestion_id"]] = record
        work_order = _work_orders.get(_work_order_by_case.get(case_id, ""))
        snapshot = _snapshot(case_id, work_order)
        _record(case_id, work_order, "decision_suggestion", actor, snapshot, snapshot, request_id,
                evidence_refs=evidence_refs, model_version=model_version,
                decision_suggestion_id=record["decision_suggestion_id"])
        return copy.deepcopy(record)


def get_suggestion(case_id: str, decision_suggestion_id: str) -> dict[str, Any]:
    """讀一份決策建議。找不到、或是別的案件的，都回 404（docs/06 第 5.2 節）。"""
    with _lock:
        record = _suggestions.get(decision_suggestion_id)
        if record is None or record["case_id"] != case_id:
            raise ApiError(404, "SUGGESTION_NOT_FOUND", "找不到這份決策建議", module=MODULE)
        return copy.deepcopy(record)


# ---------- 會改資料的操作 ----------

def create_or_update_draft(case_id: str, draft: dict[str, Any], evidence_refs: list[dict[str, Any]],
                           actor: Actor, request_id: str) -> tuple[dict[str, Any], bool]:
    """
    建立工單草稿，案件狀態變成「等待主管核准」。
    案件已經有工單時（主管退回補件、案件補完資料回來），更新同一張、版本加一；
    最早的內容、之前每一版和證據引用都保留，只追加不刪除。
    回傳 (工單, 是不是新建的)。
    """
    with _lock:
        require_case(case_id)
        work_order = _work_orders.get(_work_order_by_case.get(case_id, ""))
        before = _snapshot(case_id, work_order)
        next_state = _check(case_id, work_order, "create_draft", actor, request_id)

        created = work_order is None
        if created:
            work_order = {
                "work_order_id": str(uuid4()),
                "case_id": case_id,
                "version": 1,
                **copy.deepcopy(draft),
                "evidence_refs": copy.deepcopy(evidence_refs),
                "original_output": copy.deepcopy(draft),  # 最早的內容，之後不能蓋掉
                "draft_history": [],
                "created_by": actor.actor_id,
                "assignee_id": None,
                "completion": None,
                "verification": None,
                "notes": [],
            }
            _work_orders[work_order["work_order_id"]] = work_order
            _work_order_by_case[case_id] = work_order["work_order_id"]
        else:
            work_order["draft_history"].append(_draft_snapshot(work_order))
            work_order.update(copy.deepcopy(draft))
            known = {(ref["type"], ref["id"]) for ref in work_order["evidence_refs"]}
            work_order["evidence_refs"] += [copy.deepcopy(ref) for ref in evidence_refs
                                            if (ref["type"], ref["id"]) not in known]
            work_order["version"] += 1

        _cases[case_id] = next_state
        _record(case_id, work_order, "create_draft", actor, before, _snapshot(case_id, work_order), request_id)
        return _view(work_order), created


def edit_draft(work_order_id: str, expected_version: int, changes: dict[str, Any], edit_reason: str,
               actor: Actor, request_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """主管修改待核准草稿：版本加一、狀態不變。修改前的內容留在 draft_history。回傳 (工單, 稽核紀錄)。"""
    with _lock:
        work_order = _require_work_order(work_order_id)
        case_id = work_order["case_id"]
        before = _snapshot(case_id, work_order)
        _check(case_id, work_order, "edit_draft", actor, request_id)
        _check_version(case_id, work_order, "edit_draft", actor, expected_version, request_id)
        if not changes:
            raise _missing_field_error(list(EDITABLE_FIELDS), "no_change", "至少要修改一個欄位")

        changed_before = {name: copy.deepcopy(work_order[name]) for name in changes}
        work_order["draft_history"].append(_draft_snapshot(work_order))
        work_order.update(copy.deepcopy(changes))
        work_order["version"] += 1
        event = _record(case_id, work_order, "edit_draft", actor,
                        {**before, **changed_before}, {**_snapshot(case_id, work_order), **changes},
                        request_id, edit_reason=edit_reason)
        return _view(work_order), event


def perform_action(work_order_id: str, action: str, expected_version: int, payload: dict[str, Any],
                   actor: Actor, request_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    核准、退回、指派、開始作業、送驗、結案等動作。回傳 (工單, 稽核紀錄)。
    檢查順序：狀態機（403／409）→ 版本（409）→ 必填欄位（400）→ 才真的改資料。
    """
    with _lock:
        work_order = _require_work_order(work_order_id)
        case_id = work_order["case_id"]
        before = _snapshot(case_id, work_order)
        next_state = _check(case_id, work_order, action, actor, request_id)
        _check_version(case_id, work_order, action, actor, expected_version, request_id)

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
        _cases[case_id] = next_state
        event = _record(case_id, work_order, action, actor, before, _snapshot(case_id, work_order), request_id)
        return _view(work_order), event


# ---------- 查詢 ----------

def _require_reader(actor: Actor) -> None:
    if actor.role not in READ_ROLES:
        raise ApiError(403, "FORBIDDEN", "這個角色不能查看工單", module=MODULE)


def _visible(actor: Actor, work_order: dict[str, Any]) -> bool:
    """技師只看得到指派給自己的工單；主管和稽核看得到全部。"""
    return actor.role != "technician" or work_order["assignee_id"] == actor.actor_id


def get_work_order(work_order_id: str, actor: Actor) -> dict[str, Any]:
    _require_reader(actor)
    with _lock:
        work_order = _work_orders.get(work_order_id)
        if work_order is None or not _visible(actor, work_order):
            raise ApiError(404, "WORK_ORDER_NOT_FOUND", "找不到這張工單", module=MODULE)  # 看不到的，當作不存在
        return _view(work_order)


def list_case_work_orders(case_id: str, actor: Actor) -> list[dict[str, Any]]:
    _require_reader(actor)
    with _lock:
        require_case(case_id)
        work_order = _work_orders.get(_work_order_by_case.get(case_id, ""))
        return [_view(work_order)] if work_order and _visible(actor, work_order) else []


def list_work_orders(actor: Actor, case_state: CaseState | None = None) -> list[dict[str, Any]]:
    _require_reader(actor)
    with _lock:
        return [
            _view(work_order) for work_order in _work_orders.values()
            if _visible(actor, work_order) and case_state in (None, _cases[work_order["case_id"]])
        ]


def list_audit_events(work_order_id: str, actor: Actor) -> tuple[str, list[dict[str, Any]]]:
    """一張工單所屬案件的全部稽核紀錄（照時間順序）。回傳 (case_id, 紀錄)。"""
    if actor.role not in AUDIT_READ_ROLES:
        raise ApiError(403, "FORBIDDEN", "只有主管和稽核可以查看稽核紀錄", module=MODULE)
    with _lock:
        case_id = _require_work_order(work_order_id)["case_id"]
        return case_id, [copy.deepcopy(event) for event in _audit_events if event["case_id"] == case_id]
