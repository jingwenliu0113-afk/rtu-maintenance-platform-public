"""
M5 工單決策與結案 — API 路由

第 1 步：先把 docs/05 第 5.2～5.6 節的 8 個網址做出來，全部回傳寫死的假資料（mock），
讓整條流程先接得起來。之後再一步一步換成真的：
- 第 2 步：狀態機與角色權限（非法轉換回 409、角色不對回 403、一個案件只有一張工單）
- 第 3 步：接資料庫、Idempotency-Key、expected_version 版本檢查
- 第 7 步：由 AI 產生決策建議
"""

from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.common.schemas import CaseState, Evidence, SuccessEnvelope

router = APIRouter(prefix="/api/v1", tags=["M5 工單決策"])

# 假資料用的固定 ID（第 3 步接上資料庫後，改成資料庫產生的 UUID）
MOCK_CASE_ID = "00000000-0000-0000-0000-000000000001"
MOCK_DECISION_SUGGESTION_ID = "00000000-0000-0000-0000-000000000501"
MOCK_WORK_ORDER_ID = "00000000-0000-0000-0000-000000000502"
MOCK_AUDIT_EVENT_ID = "00000000-0000-0000-0000-000000000503"

# 假資料用的證據引用：指向 M3 的故障分析和 M4 的回答（docs/05 第 5.2 節的範例）
MOCK_EVIDENCE_REFS = [
    {"type": "record", "record_type": "fault_analysis",
     "id": "00000000-0000-0000-0000-000000000003", "version": "rtu-fault-v1.0.0"},
    {"type": "record", "record_type": "knowledge_answer",
     "id": "00000000-0000-0000-0000-000000000004", "version": "rtu-kb-v1.0.0"},
]

# 建議優先級只有這四種（docs/05 第 5.2 節）
Priority = Literal["low", "medium", "high", "critical"]

# 工單上可以做的動作（docs/05 第 4.2 節）。create_draft 走 work-order-drafts 網址，不在這裡。
Action = Literal[
    "request_more_information",
    "approve",
    "reject",
    "assign",
    "start_work",
    "submit_for_verification",
    "verify_and_close",
    "return_to_work",
]

# 每個動作的「前一個狀態 → 下一個狀態」（docs/05 第 4.2 節的表）。
# 現在只用來產生假資料；「目前狀態能不能做這個動作、角色對不對」是第 2 步要檢查的。
TRANSITIONS: dict[str, tuple[CaseState, CaseState]] = {
    "request_more_information": ("PENDING_SUPERVISOR_APPROVAL", "NEEDS_INFORMATION"),
    "approve": ("PENDING_SUPERVISOR_APPROVAL", "APPROVED"),
    "reject": ("PENDING_SUPERVISOR_APPROVAL", "REJECTED"),
    "assign": ("APPROVED", "ASSIGNED"),
    "start_work": ("ASSIGNED", "IN_PROGRESS"),
    "submit_for_verification": ("IN_PROGRESS", "PENDING_VERIFICATION"),
    "verify_and_close": ("PENDING_VERIFICATION", "CLOSED"),
    "return_to_work": ("PENDING_VERIFICATION", "IN_PROGRESS"),
}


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
    """請求格式照 docs/05 第 5.4 節。沒填的欄位代表不修改。"""
    expected_version: int
    title: str | None = None
    priority: Priority | None = None
    description: str | None = None
    recommended_actions: list[str] | None = None
    safety_notes: list[str] | None = None
    edit_reason: str


class WorkOrderActionRequest(BaseModel):
    """
    請求格式照 docs/05 第 5.5 節。action 只能填上面 Action 列出的動作，填別的會回 400。
    第 2 步一起做：依 action 檢查必填欄位（例如 reject 要有 note、assign 要有 assignee_id）。
    """
    action: Action
    expected_version: int
    note: str | None = None
    assignee_id: str | None = None
    completion: dict[str, Any] | None = None


def mock_work_order(case_id: str, work_order_id: str = MOCK_WORK_ORDER_ID) -> dict[str, Any]:
    """一張固定內容、等待主管核准的工單。查詢類的網址都回這一張。"""
    return {
        "work_order_id": work_order_id,
        "case_id": case_id,
        "case_state": "PENDING_SUPERVISOR_APPROVAL",
        "version": 1,
        "decision_suggestion_id": MOCK_DECISION_SUGGESTION_ID,
        "title": "檢查 RTU 外氣風門作動",
        "priority": "high",
        "description": "依案件證據建立的待核准草稿",
        "recommended_actions": ["確認命令與回授", "檢查致動器連結與機械阻塞"],
        "safety_notes": ["依現場 SOP 隔離設備後再檢查"],
        "created_by": "system_agent",
        "assignee_id": None,
    }


# ---------- 5.2 產生決策建議 ----------

# 唯讀、不建立新資料，所以回 200（docs/06 第 5.2 節的 201 清單裡，M5 只有「第一次建立工單草稿」）
@router.post("/cases/{case_id}/decision-suggestions", response_model=SuccessEnvelope)
def create_decision_suggestion(case_id: str, body: DecisionSuggestionRequest) -> SuccessEnvelope:
    """依 M1～M4 的結果產生工單建議。只是建議，不會改案件狀態。目前回傳固定假資料。"""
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

# 案件第一次建立工單草稿回 201 Created（docs/05 第 5.3 節）
@router.post("/cases/{case_id}/work-order-drafts", response_model=SuccessEnvelope, status_code=201)
def create_work_order_draft(case_id: str, body: WorkOrderDraftRequest) -> SuccessEnvelope:
    """
    建立等待主管核准的工單草稿。這不是核准。目前回傳固定假資料。
    第 2 步再做：案件已有工單時，改成更新同一張（回 200、版本加一），不新建。
    """
    return SuccessEnvelope(
        case_id=case_id,
        module="work_order_decision",
        status="success",
        data={
            "work_order_id": MOCK_WORK_ORDER_ID,
            "case_state": "PENDING_SUPERVISOR_APPROVAL",
            "version": 1,
            "created_by": "system_agent",
            "decision_suggestion_id": body.decision_suggestion_id,
            "title": body.title,
            "priority": body.priority,
            "description": body.description,
            "recommended_actions": body.recommended_actions,
            "safety_notes": body.safety_notes,
        },
        # 證據引用原樣保留在頂層 evidence（docs/05 第 5.3 節）
        evidence=body.evidence_refs,
        needs_human_review=True,
        model_version="mock-v0",
    )


# ---------- 5.4 主管修改待核准草稿 ----------

@router.patch("/work-orders/{work_order_id}/draft", response_model=SuccessEnvelope)
def edit_work_order_draft(work_order_id: str, body: DraftEditRequest) -> SuccessEnvelope:
    """主管修改草稿內容，版本加一。修改不等於核准，狀態不變。目前回傳固定假資料。"""
    return SuccessEnvelope(
        # 網址裡沒有 case_id；接上資料庫後，改成這張工單所屬的案件
        case_id=MOCK_CASE_ID,
        module="work_order_decision",
        status="success",
        data={
            "work_order_id": work_order_id,
            "case_state": "PENDING_SUPERVISOR_APPROVAL",
            "version": body.expected_version + 1,
            "edited_by": "supervisor",
            "edit_reason": body.edit_reason,
            "audit_event_id": MOCK_AUDIT_EVENT_ID,
        },
        # 原本的證據引用不能被修改或刪除（docs/05 第 5.4 節）
        evidence=MOCK_EVIDENCE_REFS,
        needs_human_review=True,
        model_version="mock-v0",
    )


# ---------- 5.5 狀態動作 ----------

@router.post("/work-orders/{work_order_id}/actions", response_model=SuccessEnvelope)
def perform_work_order_action(work_order_id: str, body: WorkOrderActionRequest) -> SuccessEnvelope:
    """
    核准、退回、指派、開始作業、送驗、結案等動作。目前回傳固定假資料。
    第 2 步再做：檢查目前狀態和角色，不合法回 409／403。
    """
    previous_state, next_state = TRANSITIONS[body.action]
    # 技師做的動作寫技師，其他都是主管（第 2 步改成從登入 session 取得）
    performed_by = "technician_a" if body.action in ("start_work", "submit_for_verification") else "supervisor"
    return SuccessEnvelope(
        case_id=MOCK_CASE_ID,
        module="work_order_decision",
        status="success",
        data={
            "work_order_id": work_order_id,
            "action": body.action,
            "previous_case_state": previous_state,
            "case_state": next_state,
            "version": body.expected_version + 1,
            "performed_by": performed_by,
            "performed_at": datetime.now(timezone.utc).isoformat(),
            "audit_event_id": MOCK_AUDIT_EVENT_ID,
        },
        needs_human_review=False,
        model_version="mock-v0",
    )


# ---------- 5.6 查詢 ----------

@router.get("/cases/{case_id}/work-orders", response_model=SuccessEnvelope)
def list_case_work_orders(case_id: str) -> SuccessEnvelope:
    """查一個案件的工單。一個案件只有一張，但照契約用清單回傳。目前回傳固定假資料。"""
    return SuccessEnvelope(
        case_id=case_id,
        module="work_order_decision",
        status="success",
        data={"work_orders": [mock_work_order(case_id)]},
        needs_human_review=False,
        model_version="mock-v0",
    )


@router.get("/work-orders/{work_order_id}", response_model=SuccessEnvelope)
def get_work_order(work_order_id: str) -> SuccessEnvelope:
    """查一張工單的完整內容。目前回傳固定假資料。"""
    return SuccessEnvelope(
        case_id=MOCK_CASE_ID,
        module="work_order_decision",
        status="success",
        data=mock_work_order(MOCK_CASE_ID, work_order_id),
        evidence=MOCK_EVIDENCE_REFS,
        needs_human_review=False,
        model_version="mock-v0",
    )


@router.get("/work-orders/{work_order_id}/audit-events", response_model=SuccessEnvelope)
def list_audit_events(work_order_id: str) -> SuccessEnvelope:
    """查一張工單的稽核紀錄：誰、什麼時候、根據哪些版本、做了什麼。目前回傳固定假資料。"""
    event = {
        "audit_event_id": MOCK_AUDIT_EVENT_ID,
        "work_order_id": work_order_id,
        "action": "create_draft",
        "actor_id": "system_agent",
        "role": "system_agent",
        "before": {"case_state": "PENDING_ANALYSIS"},
        "after": {"case_state": "PENDING_SUPERVISOR_APPROVAL", "version": 1},
        "timestamp": "2026-09-21T09:07:00+08:00",
        "request_id": "00000000-0000-0000-0000-000000000504",
        "correlation_id": "00000000-0000-0000-0000-000000000505",
        "evidence_versions": ["rtu-fault-v1.0.0", "rtu-kb-v1.0.0"],
        "model_version": "mock-v0",
        "index_version": "mock-index-v0",
        "fallback_used": False,
        # 防竄改：每一筆記下前一筆的雜湊值，串成一條鏈（第 3 步改成真的 SHA-256）
        "previous_hash": None,
        "event_hash": "mock-hash-0001",
    }
    return SuccessEnvelope(
        case_id=MOCK_CASE_ID,
        module="work_order_decision",
        status="success",
        data={"work_order_id": work_order_id, "audit_events": [event]},
        needs_human_review=False,
        model_version="mock-v0",
    )


@router.get("/work-orders", response_model=SuccessEnvelope)
def list_work_orders(case_state: CaseState | None = None) -> SuccessEnvelope:
    """
    跨案件的工單清單，例如主管的待核准佇列：?case_state=PENDING_SUPERVISOR_APPROVAL。
    不屬於單一案件，所以 case_id 是 null（docs/06 第 5.2 節）。目前回傳固定假資料。
    """
    work_order = mock_work_order(MOCK_CASE_ID)
    matched = [work_order] if case_state in (None, work_order["case_state"]) else []
    return SuccessEnvelope(
        case_id=None,
        module="work_order_decision",
        status="success",
        data={"work_orders": matched},
        needs_human_review=False,
        model_version="mock-v0",
    )
