"""
M5 工單決策與結案 — API 路由

第 2 步：狀態機與角色權限。
- 「誰在操作」一律從登入 session 取得（current_actor），不相信 request 裡自己填的角色或 actor_id。
- 規則在 state_machine.py；資料和稽核紀錄在 store.py（先放在記憶體，第 3 步換成資料庫）。
- 決策建議的內容還是寫死的假資料，第 7 步換成 AI。
"""

from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from app.common.auth import Actor, current_actor
from app.common.errors import ApiError
from app.common.schemas import CaseState, Evidence, SuccessEnvelope
from app.modules.work_order import store
from app.modules.work_order.state_machine import MODULE, Action

router = APIRouter(prefix="/api/v1", tags=["M5 工單決策"])

# 工單流程由固定規則（狀態機）處理，不是模型；model_version 照 docs/06 一樣要填
RULES_VERSION = "state-machine-v1"
MOCK_DECISION_SUGGESTION_ID = "00000000-0000-0000-0000-000000000501"

# 建議優先級只有這四種（docs/05 第 5.2 節）
Priority = Literal["low", "medium", "high", "critical"]


class DecisionSuggestionRequest(BaseModel):
    """請求格式照 docs/05 第 5.2 節：M1～M4 各自的紀錄 ID。缺了必填欄位，會自動回 400 ErrorEnvelope。"""
    intake_id: str
    evidence_ids: list[str] = Field(default_factory=list)
    fault_analysis_id: str
    knowledge_answer_id: str


class WorkOrderDraftRequest(BaseModel):
    """請求格式照 docs/05 第 5.3 節。"""
    decision_suggestion_id: str | None = None  # 規則版或 fallback 建草稿時，沒有決策建議
    title: str
    priority: Priority
    description: str = ""
    recommended_actions: list[str] = Field(default_factory=list)
    safety_notes: list[str] = Field(default_factory=list)
    evidence_refs: list[Evidence] = Field(default_factory=list)


class DraftEditRequest(BaseModel):
    """請求格式照 docs/05 第 5.4 節。沒填的欄位代表不修改，但至少要改一個。"""
    expected_version: int
    title: str | None = None
    priority: Priority | None = None
    description: str | None = None
    recommended_actions: list[str] | None = None
    safety_notes: list[str] | None = None
    edit_reason: str


class ChecklistItem(BaseModel):
    """檢查清單的一項：檢查什麼、有沒有通過。"""
    item: str
    passed: bool


class Completion(BaseModel):
    """技師送驗時交的完工回報（docs/05 第 5.5 節）。"""
    work_summary: str
    checklist_results: list[ChecklistItem]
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
    """依 M1～M4 的結果產生工單建議，只有主管可以看。只是建議，不會改案件狀態。內容還是固定假資料。"""
    if actor.role != "supervisor":
        raise ApiError(403, "FORBIDDEN", "只有主管可以查看決策建議", module=MODULE)
    store.require_case(case_id)
    return SuccessEnvelope(
        case_id=case_id,
        module="work_order_decision",
        status="success",
        data={
            "decision_suggestion_id": MOCK_DECISION_SUGGESTION_ID,
            "suggested_priority": "high",
            "suggested_title": "檢查 RTU 外氣風門作動",
            "suggested_actions": ["確認命令與回授", "檢查致動器連結與機械阻塞"],
        },
        confidence=0.81,
        evidence=[
            {"type": "record", "record_type": "fault_analysis",
             "id": body.fault_analysis_id, "version": "rtu-fault-v1.0.0"},
            {"type": "record", "record_type": "knowledge_answer",
             "id": body.knowledge_answer_id, "version": "rtu-kb-v1.0.0"},
        ],
        # 不論 confidence 多高，決策建議一定要人工確認（docs/05 第 5.2 節）
        needs_human_review=True,
        model_version="mock-v0",
    )


# ---------- 5.3 建立待核准草稿 ----------

# 案件第一次建立工單草稿回 201 Created；案件已經有工單時更新同一張，改回 200（docs/05 第 5.3 節）
@router.post("/cases/{case_id}/work-order-drafts", response_model=SuccessEnvelope, status_code=201)
def create_work_order_draft(case_id: str, body: WorkOrderDraftRequest, response: Response,
                            actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """建立等待主管核准的工單草稿。這不是核准。"""
    request_id = str(uuid4())
    draft = body.model_dump(exclude={"evidence_refs"})
    evidence_refs = [ref.model_dump(exclude_none=True) for ref in body.evidence_refs]
    work_order, created = store.create_or_update_draft(case_id, draft, evidence_refs, actor, request_id)
    if not created:
        response.status_code = 200
    evidence = work_order.pop("evidence_refs")
    return SuccessEnvelope(
        request_id=request_id,
        case_id=case_id,
        module="work_order_decision",
        status="success",
        data=work_order,
        evidence=evidence,
        needs_human_review=True,
        model_version=RULES_VERSION,
    )


# ---------- 5.4 主管修改待核准草稿 ----------

@router.patch("/work-orders/{work_order_id}/draft", response_model=SuccessEnvelope)
def edit_work_order_draft(work_order_id: str, body: DraftEditRequest,
                          actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """主管修改草稿內容，版本加一。修改不等於核准，狀態不變；原本的內容和證據引用保留。"""
    request_id = str(uuid4())
    changes = body.model_dump(include=set(store.EDITABLE_FIELDS), exclude_none=True)
    work_order, event = store.edit_draft(work_order_id, body.expected_version, changes, body.edit_reason,
                                         actor, request_id)
    evidence = work_order.pop("evidence_refs")
    return SuccessEnvelope(
        request_id=request_id,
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
def perform_work_order_action(work_order_id: str, body: WorkOrderActionRequest,
                              actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """核准、退回、指派、開始作業、送驗、結案等動作。角色不對回 403、狀態或版本不對回 409。"""
    request_id = str(uuid4())
    payload = body.model_dump(exclude={"action", "expected_version"})
    work_order, event = store.perform_action(work_order_id, body.action, body.expected_version, payload,
                                             actor, request_id)
    return SuccessEnvelope(
        request_id=request_id,
        case_id=work_order["case_id"],
        module="work_order_decision",
        status="success",
        data={
            "work_order_id": work_order_id,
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
