"""
M4 維修知識 RAG 查證 — API 路由

第 1 步：契約（docs/04）第 4.2、4.3 節的 4 個網址，全部先回傳寫死的假資料（mock），讓整條流程先接得起來。
之後依步驟清單換成真的檢索、引用與拒答：
- POST /cases/{case_id}/knowledge-queries             建立查證問題（第 4 步接規則版、第 6 步接 RAG）
- GET  /knowledge-answers/{knowledge_answer_id}      查一筆回答（M5 用它拿答案）
- GET  /knowledge/documents/{document_id}/chunks/{chunk_id}   開啟引用的原文段落
- POST /knowledge/reindex                            重建索引：只有 Demo 管理（admin）可以用，正式展示不得由 LLM 呼叫
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StringConstraints

from app.common.auth import Actor, current_actor
from app.common.errors import ApiError
from app.common.schemas import SuccessEnvelope

router = APIRouter(prefix="/api/v1", tags=["M4 維修知識查證"])

MODULE = "maintenance_knowledge_rag"
MOCK_VERSION = "mock-v0"
MOCK_WARNING = "這是寫死的假資料（mock），不是真的手冊查證結果"

# 假資料：照 docs/04 第 4.2 節的範例
MOCK_ANSWER_ID = "00000000-0000-0000-0000-000000000000"
MOCK_INDEX_VERSION = "rtu-kb-v1.0.0"
MOCK_DOCUMENT = {
    "document_id": "trane-doc-001",
    "document_title": "Approved RTU Service Guide",
    "document_version": "2025-01",
}
MOCK_CHUNK = {
    **MOCK_DOCUMENT,
    "chunk_id": "trane-doc-001-p42-c03",
    "page": 42,
    "section": "Outdoor Air Damper Inspection",
}

# 一定要寫內容的文字：空的、只有空白都回 400（前後的空白會去掉）
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class KnowledgeQueryRequest(BaseModel):
    """請求格式照 docs/04 第 4.2 節。缺了 query 或 query 空白，會自動回 400 ErrorEnvelope。"""
    query: NonBlank
    fault_analysis_id: str | None = None
    source_evidence_ids: list[str] = Field(default_factory=list)
    audience: Literal["supervisor", "technician"] = "supervisor"
    top_k: int = Field(default=5, ge=1, le=5)  # 預設及上限都是 5


def _mock_evidence() -> dict:
    """一筆引用（type 和 id 以外的欄位是 M4 自己的，會原樣保留在回應裡）。"""
    return {
        "type": "document_chunk",
        "id": MOCK_CHUNK["chunk_id"],
        "citation_id": "C1",
        **MOCK_CHUNK,
        "excerpt": "（假資料）...",
        "score": 0.84,
    }


def _mock_answer(case_id: str, knowledge_answer_id: str) -> SuccessEnvelope:
    return SuccessEnvelope(
        case_id=case_id,
        module=MODULE,
        status="success",
        data={
            "knowledge_answer_id": knowledge_answer_id,
            "answer": "依核准文件，可先檢查致動器連結、命令與回授是否一致，再確認風門是否有機械阻塞。[C1]",
            "answer_status": "grounded",
            "refusal_reason": None,
            "retrieval": {"index_version": MOCK_INDEX_VERSION, "returned_k": 1},
        },
        confidence=0.86,
        evidence=[_mock_evidence()],
        needs_human_review=False,
        warnings=[MOCK_WARNING],
        model_version=MOCK_VERSION,
    )


# 「建立」型的 POST 成功時回 201 Created（docs/04 第 4.2 節）
@router.post("/cases/{case_id}/knowledge-queries", response_model=SuccessEnvelope, status_code=201)
def create_knowledge_query(case_id: str, body: KnowledgeQueryRequest) -> SuccessEnvelope:
    """依案件問題查核准手冊，回傳有引用的回答或拒答。目前回傳固定假資料。"""
    return _mock_answer(case_id, MOCK_ANSWER_ID)


@router.get("/knowledge-answers/{knowledge_answer_id}", response_model=SuccessEnvelope)
def read_knowledge_answer(knowledge_answer_id: str) -> SuccessEnvelope:
    """查一筆回答（M5 用 knowledge_answer_id 拿答案）。目前回傳固定假資料。"""
    return _mock_answer(MOCK_ANSWER_ID, knowledge_answer_id)


@router.get("/knowledge/documents/{document_id}/chunks/{chunk_id}", response_model=SuccessEnvelope)
def read_document_chunk(document_id: str, chunk_id: str) -> SuccessEnvelope:
    """開啟引用的原文段落（頁碼、章節、原文）。不屬於任何案件，所以 case_id 是 null。目前回傳固定假資料。"""
    return SuccessEnvelope(
        case_id=None,
        module=MODULE,
        status="success",
        data={
            **MOCK_CHUNK,
            "document_id": document_id,
            "chunk_id": chunk_id,
            "text": "（假資料）這裡之後會是手冊原文段落。",
            "index_version": MOCK_INDEX_VERSION,
        },
        needs_human_review=False,
        warnings=[MOCK_WARNING],
        model_version=MOCK_VERSION,
    )


@router.post("/knowledge/reindex", response_model=SuccessEnvelope, status_code=201)
def reindex(actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """依文件清冊重建索引，產生新的 index version。只有 Demo 管理可以用。目前不會真的重建，回傳固定假資料。"""
    if actor.role != "admin":
        raise ApiError(403, "FORBIDDEN", "只有 Demo 管理可以重建索引", module=MODULE)
    return SuccessEnvelope(
        case_id=None,
        module=MODULE,
        status="success",
        data={"index_version": MOCK_INDEX_VERSION, "documents": 3, "chunks": 0, "rebuilt": False},
        needs_human_review=False,
        warnings=[MOCK_WARNING],
        model_version=MOCK_VERSION,
    )
