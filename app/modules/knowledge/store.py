"""
M4 查手冊 — 資料存取：誰可以查、回答與引用存進共用資料表、讀回答、開原文段落

- 回答存在共用的 knowledge_answers，引用存在 citations（db/migrations/004），掛在同一個案件的回答底下。
  回答、引用和稽核紀錄在同一個交易裡：要嘛都成功，要嘛都不算（docs/06 第 3 節）。
- 有帶 Idempotency-Key 時，同一個人用同一個 key 重送，回傳第一次的結果，不會多存一筆（docs/06 第 5.1 節）。
- 誰可以看、看不到的案件回 404：沿用共用案件頁的規則（app/common/cases.py），不另外發明一套。
"""

import hashlib
import json
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from app.common import audit, cases, db
from app.common.auth import Actor
from app.common.errors import ApiError

MODULE = "maintenance_knowledge_rag"

# 查手冊：主管、技師（只限指派給自己的案件）、系統 Agent（M5 產生工單建議時）
QUERY_ROLES = frozenset({"supervisor", "technician", "system_agent"})
# 看回答：再加上唯讀的稽核
READ_ROLES = QUERY_ROLES | {"auditor"}


def _not_found() -> ApiError:
    return ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=MODULE)


def check_case_access(case_id: str, actor: Actor, roles: frozenset[str]) -> None:
    """
    這個人能不能對這個案件做這件事：角色不對回 403；案件不存在或看不到回 404（兩者一模一樣，不透露案件存不存在）。
    看不到時，共用案件頁會在那個案件的稽核紀錄留下一筆安全紀錄。
    """
    if actor.role not in roles:
        raise ApiError(403, "FORBIDDEN", "這個角色不能使用查手冊", module=MODULE)
    try:
        cases.get_case_view(case_id, actor)
    except ApiError as error:
        if error.status_code == 404:
            raise _not_found() from None
        raise


def fault_context(case_id: str, fault_analysis_id: str) -> dict[str, Any]:
    """
    請求帶的 M3 故障分析（要是這個案件的）。只拿標籤幫忙找段落：還沒人工確認，不交給語言模型、不當答案根據。
    找不到就回 found=False（不擋查詢，回應裡看得到沒用上）。
    """
    context = {"fault_analysis_id": fault_analysis_id, "found": False, "human_confirmed": False,
               "used_for": "retrieval_only"}
    try:
        fault_analysis_id = str(UUID(fault_analysis_id))
    except ValueError:
        return context
    with db.connect() as conn:
        row = conn.execute("SELECT label, confidence, model_version FROM fault_analyses "
                           "WHERE fault_analysis_id = %s AND case_id = %s", (fault_analysis_id, case_id)).fetchone()
    if row is None:
        return context
    return {**context, "found": True, "label": row[0],
            "confidence": None if row[1] is None else float(row[1]), "model_version": row[2]}


def _fingerprint(request: dict[str, Any]) -> str:
    """請求內容的「指紋」：同一個 Idempotency-Key 如果換了內容，指紋就不一樣。"""
    return hashlib.sha256(json.dumps(request, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value) if isinstance(value, UUID) else value


def save_answer(case_id: str, actor: Actor, request_id: str, idempotency_key: str | None,
                request: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
    """
    存一筆回答和它的引用，並寫稽核紀錄。回傳存好的紀錄（跟 read_answer 回傳的格式一樣）。
    answer：query、answer、answer_status、refusal_reason、model_version、index_version、evidence、data（其他細節）。
    """
    with db.connect() as conn, conn.transaction():
        if idempotency_key:
            fingerprint = _fingerprint({"case_id": case_id, **request})
            claimed = conn.execute(
                "INSERT INTO idempotency_keys (actor_id, idempotency_key, fingerprint) VALUES (%s, %s, %s) "
                "ON CONFLICT DO NOTHING RETURNING 1", (actor.actor_id, idempotency_key, fingerprint)).fetchone()
            if not claimed:
                saved = conn.execute("SELECT fingerprint, response FROM idempotency_keys "
                                     "WHERE actor_id = %s AND idempotency_key = %s",
                                     (actor.actor_id, idempotency_key)).fetchone()
                if saved[0] != fingerprint:
                    raise ApiError(409, "IDEMPOTENCY_KEY_REUSED", "這個 Idempotency-Key 已經用在不同的請求上",
                                   module=MODULE)
                return saved[1]

        # 先鎖住案件：稽核紀錄的雜湊鏈要照順序接
        if conn.execute("SELECT 1 FROM cases WHERE case_id = %s FOR UPDATE", (case_id,)).fetchone() is None:
            raise _not_found()
        answer_id = str(uuid4())
        created_at = conn.execute(
            "INSERT INTO knowledge_answers (knowledge_answer_id, case_id, query, answer, answer_status, refusal_reason, "
            "model_version, index_version, data) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING created_at",
            (answer_id, case_id, answer["query"], answer["answer"], answer["answer_status"], answer["refusal_reason"],
             answer["model_version"], answer["index_version"],
             Jsonb({**answer["data"], "evidence": answer["evidence"]}))).fetchone()[0]
        for item in answer["evidence"]:
            conn.execute(
                "INSERT INTO citations (citation_id, case_id, knowledge_answer_id, document_id, page, section, chunk_id, "
                "excerpt) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (str(uuid4()), case_id, answer_id, item["document_id"], item["page"], item["section"],
                 item["chunk_id"], item["excerpt"]))
        event = audit.new_event(
            case_id, "knowledge_query", actor, None,
            {"knowledge_answer_id": answer_id, "answer_status": answer["answer_status"],
             "citation_chunk_ids": [item["chunk_id"] for item in answer["evidence"]],
             "fallback_reason": answer["data"].get("fallback_reason"),
             "validation_passed": (answer["data"].get("validation") or {}).get("passed"),
             "needs_human_review": answer["data"]["needs_human_review"]},
            request_id, model_version=answer["model_version"], index_version=answer["index_version"],
            fallback_used=bool(answer["data"].get("fallback_used")), method=answer["data"].get("method"))
        audit.append(conn, MODULE, event)

        record = _record(answer_id, case_id, answer["query"], answer["answer"], answer["answer_status"],
                         answer["refusal_reason"], answer["model_version"], answer["index_version"],
                         {**answer["data"], "evidence": answer["evidence"]}, created_at)
        if idempotency_key:
            conn.execute("UPDATE idempotency_keys SET status_code = 201, response = %s "
                         "WHERE actor_id = %s AND idempotency_key = %s",
                         (Jsonb(record), actor.actor_id, idempotency_key))
        return record


def _record(answer_id, case_id, query, answer, answer_status, refusal_reason, model_version, index_version, data,
            created_at) -> dict[str, Any]:
    return {"knowledge_answer_id": _plain(answer_id), "case_id": _plain(case_id), "query": query, "answer": answer,
            "answer_status": answer_status, "refusal_reason": refusal_reason, "model_version": model_version,
            "index_version": index_version, "data": data, "created_at": _plain(created_at)}


def read_answer(knowledge_answer_id: str, actor: Actor) -> dict[str, Any]:
    """讀一筆回答。找不到、或看不到那個案件，一律回 404（不透露回答存不存在）。"""
    if actor.role not in READ_ROLES:
        raise ApiError(403, "FORBIDDEN", "這個角色不能查看查手冊的回答", module=MODULE)
    not_found = ApiError(404, "KNOWLEDGE_ANSWER_NOT_FOUND", "找不到這筆回答", module=MODULE)
    try:
        knowledge_answer_id = str(UUID(knowledge_answer_id))
    except ValueError:
        raise not_found from None
    with db.connect() as conn:
        row = conn.execute(
            "SELECT knowledge_answer_id, case_id, query, answer, answer_status, refusal_reason, model_version, "
            "index_version, data, created_at FROM knowledge_answers WHERE knowledge_answer_id = %s",
            (knowledge_answer_id,)).fetchone()
    if row is None:
        raise not_found
    try:
        check_case_access(str(row[1]), actor, READ_ROLES)
    except ApiError as error:
        if error.status_code == 404:
            raise not_found from None
        raise
    return _record(*row)


def read_chunk(conn: psycopg.Connection, document_id: str, chunk_id: str,
               index_version: str | None = None) -> dict[str, Any] | None:
    """
    一段原文。有指定 index_version 時只找那個版本（回答的引用連結都帶著回答建立時的版本，
    之後換了索引、同一個 chunk_id 的內容變了，打開的還是當時引用的那段）。
    沒指定時（舊的連結），同一個 chunk_id 在好幾個索引版本裡都有，優先用使用中的版本，其次是最新的版本。
    找不到回 None。
    """
    row = conn.execute(
        "SELECT c.chunk_id, c.document_id, d.title, d.document_version, c.page, c.printed_page, c.section, "
        "c.heading_path, c.text, c.index_version, v.is_active FROM knowledge_chunks c "
        "JOIN knowledge_index_versions v USING (index_version) JOIN knowledge_documents d USING (document_id) "
        "WHERE c.document_id = %s AND c.chunk_id = %s AND (%s::text IS NULL OR c.index_version = %s) "
        "ORDER BY v.is_active DESC, v.created_at DESC LIMIT 1",
        (document_id, chunk_id, index_version, index_version)).fetchone()
    if row is None:
        return None
    keys = ("chunk_id", "document_id", "document_title", "document_version", "page", "printed_page", "section",
            "heading_path", "text", "index_version", "index_active")
    return dict(zip(keys, row))
