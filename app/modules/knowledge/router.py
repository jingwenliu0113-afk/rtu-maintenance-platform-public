"""
M4 維修知識 RAG 查證 — API 路由（契約 docs/04 第 4.2、4.3 節）

- POST /cases/{case_id}/knowledge-queries             查手冊：第 4 步是規則版（全文檢索前 5 段原文，不用 AI）
- GET  /knowledge-answers/{knowledge_answer_id}      查一筆回答（M5 用它拿答案）
- GET  /knowledge/documents/{document_id}/chunks/{chunk_id}   開啟引用的原文段落
- POST /knowledge/reindex                            重建索引：只有 Demo 管理（admin）可以用，正式展示不得由 LLM 呼叫

「誰在操作」一律從登入 session 取得（current_actor），不相信 request 裡自己填的角色。
回答、引用存在共用的 knowledge_answers、citations，並寫稽核紀錄（store.py）。
"""

import time
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel, Field, StringConstraints

from app.common import audit, db
from app.common.auth import Actor, current_actor
from app.common.errors import ApiError
from app.common.schemas import SuccessEnvelope
from app.modules.knowledge import glossary, index, retrieval, store
from app.modules.knowledge.store import MODULE

router = APIRouter(prefix="/api/v1", tags=["M4 維修知識查證"])

BASELINE_VERSION = "keyword-baseline-v1"
BASELINE_WARNING = "規則版（不用 AI）只列出最相關的原文段落，沒有整理成答案，也不會判斷手冊是否真的有答案"
NO_TERMS = "問題裡沒有對得上手冊用語的關鍵字，找不到可以引用的段落。請查閱原廠文件，或交由資深人員確認。"
NO_HITS = "手冊裡找不到相關的段落。請查閱原廠文件，或交由資深人員確認。"

# 一定要寫內容的文字：空的、只有空白都回 400（前後的空白會去掉）
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
# 選填：同一個請求重送時用同一個值，只會存一筆回答（docs/06 第 5.1 節）
IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key", description="同一個請求重送時用同一個值")]


class KnowledgeQueryRequest(BaseModel):
    """請求格式照 docs/04 第 4.2 節。缺了 query 或 query 空白，會自動回 400 ErrorEnvelope。"""
    query: NonBlank
    fault_analysis_id: str | None = None
    source_evidence_ids: list[str] = Field(default_factory=list)
    audience: Literal["supervisor", "technician"] = "supervisor"
    top_k: int = Field(default=5, ge=1, le=5)  # 預設及上限都是 5


def _evidence(number: int, hit: retrieval.Hit, index_version: str) -> dict[str, Any]:
    """
    一筆引用：citation_id 是 C1、C2……；source_url 開得到那一段原文（不是文件首頁），
    而且帶著回答建立時的索引版本：之後換了索引，打開的還是當時引用的那段。
    """
    return {
        "type": "document_chunk",
        "id": hit.chunk_id,
        "locator": f"page={hit.page}",
        "citation_id": f"C{number}",
        "document_id": hit.document_id,
        "document_title": hit.document_title,
        "document_version": hit.document_version,
        "page": hit.page,
        "printed_page": hit.printed_page,
        "section": hit.section,
        "chunk_id": hit.chunk_id,
        "excerpt": hit.excerpt,
        "score": hit.score,
        "source_url": (f"/api/v1/knowledge/documents/{hit.document_id}/chunks/{hit.chunk_id}"
                       f"?index_version={quote(index_version, safe='')}"),
    }


def baseline_answer(query: str, phrases: list[str], hits: list[retrieval.Hit], index_version: str) -> dict[str, Any]:
    """規則版的回答：找得到就列出原文段落（grounded），找不到就是證據不足（不憑空回答）。"""
    evidence = [_evidence(number, hit, index_version) for number, hit in enumerate(hits, start=1)]
    grounded = bool(evidence)
    refusal = None if grounded else (NO_TERMS if not phrases else NO_HITS)
    return {
        "query": query,
        "answer": (f"規則版（不用 AI）：以下是手冊中跟問題最相關的 {len(evidence)} 段原文，請直接閱讀原文與頁碼判斷。"
                   if grounded else None),
        "answer_status": "grounded" if grounded else "insufficient_evidence",
        "refusal_reason": refusal,
        "model_version": BASELINE_VERSION,
        "index_version": index_version,
        "evidence": evidence,
        "data": {
            "method": "keyword_baseline",
            "status": "success" if grounded else "needs_review",
            "needs_human_review": True,  # 規則版只列原文，一定要人讀過才能用
            "warnings": [BASELINE_WARNING],
            "fallback_used": False,
            "supported_actions": [],  # 規則版不整理處置步驟
            "retrieval": {"index_version": index_version, "returned_k": len(evidence), "query_terms": phrases,
                          "glossary_version": glossary.GLOSSARY_VERSION},
        },
    }


def answer_envelope(record: dict[str, Any]) -> SuccessEnvelope:
    """存好的回答 → 共同回應格式（POST 和 GET 回的一模一樣）。"""
    data = record["data"]
    return SuccessEnvelope(
        case_id=record["case_id"],
        module=MODULE,
        status=data["status"],
        data={
            "knowledge_answer_id": record["knowledge_answer_id"],
            "query": record["query"],
            "answer": record["answer"],
            "answer_status": record["answer_status"],
            "refusal_reason": record["refusal_reason"],
            "method": data["method"],
            "supported_actions": data.get("supported_actions", []),
            "retrieval": data["retrieval"],
        },
        confidence=None,
        evidence=data["evidence"],
        needs_human_review=data["needs_human_review"],
        warnings=data["warnings"],
        model_version=record["model_version"],
        processing_ms=data.get("processing_ms", 0),
        created_at=record["created_at"],
    )


# 「建立」型的 POST 成功時回 201 Created（docs/04 第 4.2 節）；證據不足也是一筆回答，一樣回 201
@router.post("/cases/{case_id}/knowledge-queries", response_model=SuccessEnvelope, status_code=201)
def create_knowledge_query(case_id: str, body: KnowledgeQueryRequest, idempotency_key: IdempotencyKey = None,
                           actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """依案件問題查核准手冊（規則版：全文檢索前 5 段原文），存成一筆回答。"""
    store.check_case_access(case_id, actor, store.QUERY_ROLES)
    started = time.perf_counter()
    with db.connect() as conn:
        version = index.active_version(conn)
        if version is None:
            raise ApiError(503, "INDEX_NOT_READY", "知識庫還沒建立索引，請 Demo 管理重建索引", module=MODULE,
                           retryable=True)
        phrases, hits = retrieval.keyword_search(conn, body.query, version, body.top_k)
    answer = baseline_answer(body.query, phrases, hits, version)
    answer["data"].update(fault_analysis_id=body.fault_analysis_id, source_evidence_ids=body.source_evidence_ids,
                          audience=body.audience, top_k=body.top_k,
                          processing_ms=int((time.perf_counter() - started) * 1000))
    record = store.save_answer(case_id, actor, str(uuid4()), idempotency_key, body.model_dump(), answer)
    return answer_envelope(record)


@router.get("/knowledge-answers/{knowledge_answer_id}", response_model=SuccessEnvelope)
def read_knowledge_answer(knowledge_answer_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """查一筆回答（M5 用 knowledge_answer_id 拿答案）。找不到或看不到那個案件，回 404。"""
    return answer_envelope(store.read_answer(knowledge_answer_id, actor))


@router.get("/knowledge/documents/{document_id}/chunks/{chunk_id}", response_model=SuccessEnvelope)
def read_document_chunk(document_id: str, chunk_id: str, actor: Actor = Depends(current_actor),
                        index_version: Annotated[str | None, Query(
                            description="回答建立時的索引版本（引用的 source_url 都有帶）；沒帶就用使用中的版本")] = None,
                        ) -> SuccessEnvelope:
    """
    開啟引用的原文段落（PDF 頁碼、章節、原文）。手冊內容不屬於任何案件，所以 case_id 是 null。
    有帶 index_version 時只開那個版本的段落，那個版本沒有這段就回 404。
    """
    with db.connect() as conn:
        chunk = store.read_chunk(conn, document_id, chunk_id, index_version)
    if chunk is None:
        raise ApiError(404, "CHUNK_NOT_FOUND", "找不到這段原文", module=MODULE)
    return SuccessEnvelope(
        case_id=None,
        module=MODULE,
        status="success",
        data=chunk,
        evidence=[{"type": "document_chunk", "id": chunk["chunk_id"], "locator": f"page={chunk['page']}"}],
        needs_human_review=False,
        model_version=BASELINE_VERSION,
    )


@router.post("/knowledge/reindex", response_model=SuccessEnvelope, status_code=201)
def reindex(actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """依文件清冊和切好的段落重建索引（同一組段落不會重複寫入）。只有 Demo 管理可以用。"""
    if actor.role != "admin":
        raise ApiError(403, "FORBIDDEN", "只有 Demo 管理可以重建索引", module=MODULE)
    request_id = str(uuid4())
    try:
        with db.connect() as conn, conn.transaction():
            before = index.active_version(conn)
            result = index.build_index(actor.actor_id, conn=conn)
            event = audit.new_event(None, "knowledge_reindex", actor, {"index_version": before},
                                    {"index_version": result["index_version"], "created": result["created"]},
                                    request_id, index_version=result["index_version"])
            audit.append(conn, MODULE, event)
    except index.IndexSourceError as error:
        raise ApiError(409, "INDEX_SOURCE_NOT_READY", str(error), module=MODULE) from None
    return SuccessEnvelope(
        case_id=None,
        module=MODULE,
        status="success",
        data=result,
        needs_human_review=False,
        model_version=BASELINE_VERSION,
    )
