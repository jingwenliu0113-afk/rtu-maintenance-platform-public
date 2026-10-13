"""
M5 工單決策與結案 — API 路由

- 「誰在操作」一律從登入 session 取得（current_actor），不相信 request 裡自己填的角色或 actor_id。
- 狀態機規則在 state_machine.py；資料和稽核紀錄在 store.py（存在共用的 PostgreSQL）。
- 會改資料的請求都要帶 Idempotency-Key header：同一個 key 重送，回傳第一次的結果（docs/05 第 5.1 節）。
- 決策建議預設用 AI 版（agent.py：受限 Agent，模型不能用或輸出不合格時自動改用規則版的固定模板）；
  規則版（baseline.py）的優先級是安全下限，也可以指定只用規則版來比較。
  上游結果從 upstream.py 讀（第 8 步接上真的 M1～M4）。
"""

import time
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, Field, StringConstraints

from app.common.auth import Actor, current_actor
from app.common.errors import ApiError
from app.common.schemas import CaseState, Evidence, SuccessEnvelope
from app.modules.work_order import agent, review, store, upstream
from app.modules.work_order.state_machine import MODULE, Action

router = APIRouter(prefix="/api/v1", tags=["M5 工單決策"])

# 工單流程由固定規則（狀態機）處理，不是模型；model_version 照 docs/06 一樣要填
RULES_VERSION = "state-machine-v1"

# 建議優先級只有這四種（docs/05 第 5.2 節）
Priority = Literal["low", "medium", "high", "critical"]

# 會改資料的請求一定要帶的 header；沒帶會自動回 400
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", description="同一個請求重送時用同一個值")]

# 一定要寫內容的文字：空的、只有空白都回 400（前後的空白會去掉）
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

# 草稿的欄位 → 決策建議裡對應的欄位（用來看建立草稿時，有沒有改掉建議的內容）
SUGGESTION_FIELDS = {"title": "suggested_title", "priority": "suggested_priority", "description": "description",
                     "recommended_actions": "suggested_actions", "safety_notes": "safety_notes"}


class DecisionSuggestionRequest(BaseModel):
    """請求格式照 docs/05 第 5.2 節：M1～M4 各自的紀錄 ID。缺了必填欄位，會自動回 400 ErrorEnvelope。"""
    intake_id: str
    evidence_ids: list[str] = Field(default_factory=list)
    fault_analysis_id: str
    knowledge_answer_id: str
    # 選填：llm＝AI 版（預設；模型不能用時自動改用固定模板）；rule_baseline＝只用規則版（比較用）
    method: Literal["llm", "rule_baseline"] = "llm"


class ReviewedFields(BaseModel):
    """主管審完的五個欄位（審核表單一開始就是建議的內容；有改才不一樣）。"""
    title: str = ""
    priority: Priority
    description: str = ""
    recommended_actions: list[str] = Field(default_factory=list)
    safety_notes: list[str] = Field(default_factory=list)


class SuggestionReviewRequest(BaseModel):
    fields: ReviewedFields
    reasons: dict[str, str] = Field(default_factory=dict)   # 改了的欄位 → 理由
    no_change_confirmed: bool = False                        # 都沒改：主管明講「不用改」
    note: str | None = None


class WorkOrderDraftRequest(BaseModel):
    """請求格式照 docs/05 第 5.3 節。"""
    decision_suggestion_id: str | None = None  # 規則版或 fallback 建草稿時，沒有決策建議
    title: NonBlank
    priority: Priority
    description: str = ""
    recommended_actions: list[str] = Field(default_factory=list)
    safety_notes: list[str] = Field(default_factory=list)
    evidence_refs: list[Evidence] = Field(default_factory=list)


class DraftEditRequest(BaseModel):
    """請求格式照 docs/05 第 5.4 節。沒填的欄位代表不修改，但至少要改一個。"""
    expected_version: int
    title: NonBlank | None = None
    priority: Priority | None = None
    description: str | None = None
    recommended_actions: list[str] | None = None
    safety_notes: list[str] | None = None
    edit_reason: NonBlank


class ChecklistItem(BaseModel):
    """檢查清單的一項：檢查什麼、有沒有通過。"""
    item: str
    passed: bool


class Completion(BaseModel):
    """技師送驗時交的完工回報（docs/05 第 5.5 節）。做了什麼一定要寫，至少要有一項檢查結果。"""
    work_summary: NonBlank
    checklist_results: list[ChecklistItem] = Field(min_length=1)
    attachments: list[str]
    technician_note: str


class WorkOrderActionRequest(BaseModel):
    """
    請求格式照 docs/05 第 5.5 節。action 只能填 state_machine.py 列出的 8 個動作，填別的回 400。
    每個動作一定要填的欄位（例如 reject 要有 note），沒填回 400。
    """
    action: Action
    expected_version: int
    note: str | None = None
    assignee_id: str | None = None
    completion: Completion | None = None
    verification_checklist: list[ChecklistItem] | None = None  # 主管結案時必填


# ---------- 5.2 產生決策建議 ----------

# 唯讀、不建立新資料，所以回 200（docs/05 第 5.2 節）
@router.post("/cases/{case_id}/decision-suggestions", response_model=SuccessEnvelope)
def create_decision_suggestion(case_id: str, body: DecisionSuggestionRequest,
                               actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    依 M1～M4 的結果產生工單建議（預設 AI 版，不能用時改用固定模板）。主管和 AI（system_agent）可以用（docs/06 第 3 節）。
    只是建議，不會改案件狀態；建議原樣保留（包含模型的原始輸出），並記一筆稽核紀錄。
    """
    started = time.perf_counter()
    if actor.role not in ("supervisor", "system_agent"):
        raise ApiError(403, "FORBIDDEN", "只有主管和系統可以產生決策建議", module=MODULE)
    store.require_case(case_id)
    request_id = str(uuid4())

    # 引用的上游紀錄都必須屬於這個案件，不符就 404
    intake = upstream.get("intake", body.intake_id, case_id)
    photos = [upstream.get("evidence", evidence_id, case_id) for evidence_id in body.evidence_ids]
    fault_analysis = upstream.get("fault_analysis", body.fault_analysis_id, case_id)
    knowledge_answer = upstream.get("knowledge_answer", body.knowledge_answer_id, case_id)
    evidence_refs = [
        {"type": "record", "record_type": record["record_type"], "id": record["id"], "version": record["version"]}
        for record in (intake, *photos, fault_analysis, knowledge_answer)
    ]

    suggestion = agent.suggest(intake, fault_analysis, knowledge_answer, method=body.method,
                               photos=[photo["data"] for photo in photos])
    record = store.save_suggestion(case_id, suggestion, evidence_refs, suggestion["model_version"], actor, request_id)
    return SuccessEnvelope(
        request_id=request_id,
        case_id=case_id,
        module="work_order_decision",
        # 上游有問題（信心不足、缺資料、查手冊沒依據）或 AI 沒有用上時回 needs_review，不硬猜（docs/06 第 5.2 節）
        status="needs_review" if suggestion["warning_codes"] else "success",
        # 模型的原始輸出（agent_trace）存在建議紀錄裡，不放進回應
        data={"decision_suggestion_id": record["decision_suggestion_id"],
              **{key: value for key, value in suggestion.items() if key != "agent_trace"}},
        confidence=None,  # 規則版和這個模型都沒有校準過的信心分數，不虛構
        evidence=evidence_refs,
        # 不論怎麼產生，決策建議一定要人工確認（docs/05 第 5.2 節）
        needs_human_review=True,
        warnings=suggestion["warnings"],
        model_version=suggestion["model_version"],
        processing_ms=int((time.perf_counter() - started) * 1000),
    )


# ---------- 5.3 建立待核准草稿 ----------

def apply_suggestion(draft: dict[str, Any], suggestion: dict[str, Any]) -> dict[str, Any]:
    """
    草稿引用決策建議時：把建議的警告帶進草稿（系統檢查的 warnings、模型自己寫的 model_warnings 分開放），
    回傳草稿來源 origin。changed_fields：建立時跟建議不一樣的欄位（空的＝完全照建議），
    換掉內容就不能看起來像 AI 原樣寫的。API 和展示資料（demo.py）都用這裡，兩邊才會一樣。
    """
    draft["warnings"], draft["warning_codes"] = suggestion["warnings"], suggestion["warning_codes"]
    draft["model_warnings"] = suggestion.get("model_warnings") or []
    return {"method": suggestion["method"], "model_version": suggestion["model_version"],
            "fallback_used": bool(suggestion.get("fallback_used")),
            "changed_fields": [field for field, key in SUGGESTION_FIELDS.items() if draft[field] != suggestion.get(key)]}


# 案件第一次建立工單草稿回 201 Created；案件已經有工單時更新同一張，改回 200（docs/05 第 5.3 節）
@router.post("/cases/{case_id}/work-order-drafts", response_model=SuccessEnvelope, status_code=201)
def create_work_order_draft(case_id: str, body: WorkOrderDraftRequest, response: Response,
                            idempotency_key: IdempotencyKey,
                            actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    建立等待主管核准的工單草稿。這不是核准。
    有引用決策建議時，建議的警告和證據引用一起帶進草稿，主管看得到（docs/05 第 10 節）。
    引用的上游紀錄查不到或屬於別的案件，回 404、留安全紀錄（docs/06 第 5.2 節）。
    """
    draft = body.model_dump(exclude={"evidence_refs"})
    evidence_refs = [ref.model_dump(exclude_none=True) for ref in body.evidence_refs]
    draft["warnings"], draft["warning_codes"], draft["model_warnings"] = [], [], []
    origin = None  # 草稿是怎麼來的：AI、固定模板（fallback）、規則版；主管自己填的就是 None
    if body.decision_suggestion_id:
        suggestion = store.get_suggestion(case_id, body.decision_suggestion_id)  # 別的案件的建議回 404
        evidence_refs = suggestion["evidence_refs"] + evidence_refs
        origin = apply_suggestion(draft, suggestion)

    result = store.create_or_update_draft(case_id, draft, evidence_refs, actor, str(uuid4()), idempotency_key,
                                          origin=origin)
    response.status_code = result["status_code"]  # 第一次建立 201；更新同一張 200；重送時跟第一次一樣
    work_order = result["work_order"]
    evidence = work_order.pop("evidence_refs")
    return SuccessEnvelope(
        request_id=result["event"]["request_id"],
        case_id=work_order["case_id"],
        module="work_order_decision",
        status="needs_review" if work_order["warnings"] else "success",
        data=work_order,
        evidence=evidence,
        needs_human_review=True,
        warnings=work_order["warnings"],
        model_version=RULES_VERSION,
    )


# ---------- 5.4 主管修改待核准草稿 ----------

@router.patch("/work-orders/{work_order_id}/draft", response_model=SuccessEnvelope)
def edit_work_order_draft(work_order_id: str, body: DraftEditRequest, idempotency_key: IdempotencyKey,
                          actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """主管修改草稿內容，版本加一。修改不等於核准，狀態不變；原本的內容和證據引用保留。"""
    changes = body.model_dump(include=set(store.EDITABLE_FIELDS), exclude_none=True)
    result = store.edit_draft(work_order_id, body.expected_version, changes, body.edit_reason,
                              actor, str(uuid4()), idempotency_key)
    work_order, event = result["work_order"], result["event"]
    evidence = work_order.pop("evidence_refs")
    return SuccessEnvelope(
        request_id=event["request_id"],
        case_id=work_order["case_id"],
        module="work_order_decision",
        status="success",
        data={**work_order, "edited_by": actor.actor_id, "edit_reason": body.edit_reason,
              "audit_event_id": event["audit_event_id"]},
        evidence=evidence,
        needs_human_review=True,
        model_version=RULES_VERSION,
    )


# ---------- 5.5 狀態動作 ----------

@router.post("/work-orders/{work_order_id}/actions", response_model=SuccessEnvelope)
def perform_work_order_action(work_order_id: str, body: WorkOrderActionRequest, idempotency_key: IdempotencyKey,
                              actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """核准、退回、指派、開始作業、送驗、結案等動作。角色不對回 403、狀態或版本不對回 409。"""
    payload = body.model_dump(exclude={"action", "expected_version"})
    result = store.perform_action(work_order_id, body.action, body.expected_version, payload,
                                  actor, str(uuid4()), idempotency_key)
    work_order, event = result["work_order"], result["event"]
    return SuccessEnvelope(
        request_id=event["request_id"],
        case_id=work_order["case_id"],
        module="work_order_decision",
        status="success",
        data={
            "work_order_id": work_order["work_order_id"],
            "action": body.action,
            "previous_case_state": event["before"]["case_state"],
            "case_state": work_order["case_state"],
            "version": work_order["version"],
            "performed_by": actor.actor_id,
            "performed_at": event["timestamp"],
            "audit_event_id": event["audit_event_id"],
        },
        needs_human_review=False,
        model_version=RULES_VERSION,
    )


# ---------- 5.6 查詢 ----------

@router.get("/cases/{case_id}/work-orders", response_model=SuccessEnvelope)
def list_case_work_orders(case_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """查一個案件的工單。一個案件只有一張，但照契約用清單回傳。"""
    work_orders = store.list_case_work_orders(case_id, actor)
    return SuccessEnvelope(
        case_id=case_id,
        module="work_order_decision",
        status="success",
        data={"work_orders": work_orders},
        needs_human_review=False,
        model_version=RULES_VERSION,
    )


@router.get("/work-orders/{work_order_id}", response_model=SuccessEnvelope)
def get_work_order(work_order_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """查一張工單的完整內容。技師只看得到指派給自己的。"""
    work_order = store.get_work_order(work_order_id, actor)
    evidence = work_order.pop("evidence_refs")
    return SuccessEnvelope(
        case_id=work_order["case_id"],
        module="work_order_decision",
        status="success",
        data=work_order,
        evidence=evidence,
        needs_human_review=False,
        warnings=work_order["warnings"],
        model_version=RULES_VERSION,
    )


@router.get("/work-orders/{work_order_id}/audit-events", response_model=SuccessEnvelope)
def list_audit_events(work_order_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """查一張工單的稽核紀錄：誰、什麼時候、根據哪些版本、做了什麼。只有主管和稽核看得到。"""
    case_id, events = store.list_audit_events(work_order_id, actor)
    return SuccessEnvelope(
        case_id=case_id,
        module="work_order_decision",
        status="success",
        data={"work_order_id": work_order_id, "audit_events": events},
        needs_human_review=False,
        model_version=RULES_VERSION,
    )


@router.get("/work-orders", response_model=SuccessEnvelope)
def list_work_orders(case_state: CaseState | None = None,
                     actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    跨案件的工單清單，例如主管的待核准佇列：?case_state=PENDING_SUPERVISOR_APPROVAL。
    不屬於單一案件，所以 case_id 是 null（docs/06 第 5.2 節）。技師只看得到指派給自己的。
    """
    return SuccessEnvelope(
        case_id=None,
        module="work_order_decision",
        status="success",
        data={"work_orders": store.list_work_orders(actor, case_state)},
        needs_human_review=False,
        model_version=RULES_VERSION,
    )


# ---------- 主管逐案審核（M5 比較用；組長 10/12、10/13） ----------

@router.post("/cases/{case_id}/decision-suggestions/{decision_suggestion_id}/reviews", response_model=SuccessEnvelope,
             status_code=201)
def create_suggestion_review(case_id: str, decision_suggestion_id: str, body: SuggestionReviewRequest,
                             idempotency_key: IdempotencyKey,
                             actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    主管審一份決策建議：送出審完的五個欄位，伺服器比對算出改了哪些欄位（改了要寫理由；都沒改要明講不用改，也留紀錄）。
    只有主管能送，系統帳號（AI）、技師、報修者一律 403：人工修改結果不能由 AI 代填。一份建議只能審一次（409）。
    建議找不到或屬於別的案件回 404。這是比較規則版和 AI 版用的紀錄，不會改工單或案件狀態。
    要帶 Idempotency-Key：同一個 key、同樣內容重送回傳第一次的結果；同一個 key 換了內容回 409 IDEMPOTENCY_KEY_REUSED。
    """
    if actor.role != "supervisor":
        raise ApiError(403, "FORBIDDEN", "只有主管可以審核建議（人工修改結果不能由 AI 或其他角色代填）", module=MODULE)
    saved = review.save_review(case_id, decision_suggestion_id, body.fields.model_dump(), body.reasons,
                               body.no_change_confirmed, body.note, actor, idempotency_key)
    return SuccessEnvelope(
        request_id=str(uuid4()), case_id=case_id, module="work_order_decision", status="success", data=saved,
        confidence=None, evidence=[], needs_human_review=False, warnings=[], model_version=RULES_VERSION,
    )
