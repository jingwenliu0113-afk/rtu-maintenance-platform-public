"""
共用回應格式（依 06_共同整合契約 第 5 節）

五個模組的 API 一律用這裡的 SuccessEnvelope / ErrorEnvelope 回傳。
不要自己定義新的回應格式。各模組自己的欄位放在 data 裡面。
"""

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


# 模組代號：每個人回傳時填自己的
ModuleName = Literal[
    "intake",                       # M1 報修受理
    "evidence_ocr",                 # M2 影像與警報碼
    "rtu_fault_analysis",           # M3 故障分析
    "maintenance_knowledge_rag",    # M4 維修知識查證
    "work_order_decision",          # M5 工單決策
    "common",                       # 共用端點
]

# 案件狀態：全組唯一一套，不可自己新增
CaseState = Literal[
    "INTAKE_DRAFT",
    "NEEDS_INFORMATION",
    "PENDING_ANALYSIS",
    "PENDING_SUPERVISOR_APPROVAL",
    "APPROVED",
    "REJECTED",
    "ASSIGNED",
    "IN_PROGRESS",
    "PENDING_VERIFICATION",
    "CLOSED",
]

# 證據型別
EvidenceType = Literal[
    "document_chunk",
    "image",
    "sensor_window",
    "message",
    "model_feature",
    "record",
]


class Evidence(BaseModel):
    """
    一項可追溯的證據。每個模組的判斷都要附上來源。

    type 和 id 是必填；各模組可以再加自己的欄位（例如 M4 的 citation_id、page、
    section、excerpt，M3 的 feature），會原樣保留在回應裡（docs/06 第 5.2 節）。
    """
    model_config = ConfigDict(extra="allow")

    type: EvidenceType
    id: str
    locator: str | None = None
    score: float | None = None


class SuccessEnvelope(BaseModel):
    """所有成功回應的外框。五個模組共用。"""
    request_id: str = Field(default_factory=lambda: str(uuid4()))
    case_id: str | None = None
    module: ModuleName
    status: Literal["success", "partial", "needs_review"] = "success"
    data: dict[str, Any] = Field(default_factory=dict)
    confidence: float | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    needs_human_review: bool = True
    warnings: list[str] = Field(default_factory=list)
    model_version: str
    processing_ms: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    retryable: bool = False


class ErrorEnvelope(BaseModel):
    """所有錯誤回應的外框。五個模組共用。"""
    request_id: str = Field(default_factory=lambda: str(uuid4()))
    case_id: str | None = None
    module: ModuleName
    status: Literal["error"] = "error"
    error: ErrorDetail
    trace_id: str = Field(default_factory=lambda: str(uuid4()))
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
