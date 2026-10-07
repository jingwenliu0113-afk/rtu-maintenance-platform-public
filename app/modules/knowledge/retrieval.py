"""
規則版檢索：PostgreSQL 全文檢索找最相關的段落（M4 第 4 步；docs/04 第 6 節的非 AI baseline）

不用 embedding、reranker 或語言模型：
1. 用術語對照（glossary.py）把中文問題換成手冊用的英文說法；
2. 每個說法各自轉成全文檢索條件（同一個說法裡的字都要出現），段落只要符合任何一個說法就是候選；
3. 排序：每個說法的 ts_rank_cd（章節的權重比正文高）乘上這個說法的權重後相加。
   權重看這個說法在幾段裡出現過（IDF：ln(總段數 / (1 + 出現的段數))）：越少見的說法越有鑑別力。
   不加權的話，check、compressor、module 這種到處都有的詞會把 outdoor air damper、E-15 這種關鍵說法擠掉。
4. 取前 top_k 段，附上文件、頁碼、章節、摘錄與分數。
分數 = 加權後的總和 ÷ 所有說法的權重總和，介於 0～1；只能在同一次查詢裡比大小。
"""

from dataclasses import dataclass
from urllib.parse import quote

import psycopg
from psycopg import sql

from app.modules.knowledge import glossary

MAX_TOP_K = 5
EXCERPT_OPTIONS = 'MaxWords=45, MinWords=20, MaxFragments=1, StartSel="", StopSel="", FragmentDelimiter=" … "'


@dataclass(frozen=True)
class Hit:
    """一段找到的原文。"""
    chunk_id: str
    document_id: str
    document_title: str
    document_version: str
    page: int
    printed_page: int | None
    section: str | None
    excerpt: str
    score: float


_SEARCH = """
WITH terms (phrase, query) AS (VALUES {terms}),
usable AS (  -- 只剩停用字的說法（例如 the）轉出來是空的條件，不用
    SELECT phrase, query FROM terms WHERE numnode(query) > 0
),
total AS (SELECT count(*)::float AS chunks FROM knowledge_chunks WHERE index_version = %(version)s),
weights AS (
    SELECT u.phrase, u.query,
           greatest(ln((SELECT chunks FROM total) / (1 + count(c.chunk_id))), 0) AS weight
    FROM usable u LEFT JOIN knowledge_chunks c ON c.index_version = %(version)s AND c.tsv @@ u.query
    GROUP BY u.phrase, u.query
),
scored AS (
    SELECT c.chunk_id, sum(w.weight * ts_rank_cd(c.tsv, w.query, 32)) AS raw_score
    FROM knowledge_chunks c JOIN weights w ON c.tsv @@ w.query
    WHERE c.index_version = %(version)s AND w.weight > 0
    GROUP BY c.chunk_id
),
combined AS (SELECT {any_query} AS query)
SELECT c.chunk_id, c.document_id, d.title, d.document_version, c.page, c.printed_page, c.section,
       ts_headline('english', c.text, combined.query, %(options)s) AS excerpt,
       s.raw_score / nullif((SELECT sum(weight) FROM weights), 0) AS score
FROM scored s
JOIN knowledge_chunks c ON c.index_version = %(version)s AND c.chunk_id = s.chunk_id
JOIN knowledge_documents d ON d.document_id = c.document_id, combined
ORDER BY score DESC, c.chunk_id
LIMIT %(top_k)s
"""


def _tsqueries(phrases: list[str]) -> list[sql.Composable]:
    return [sql.SQL("plainto_tsquery('english', {})").format(sql.Literal(phrase)) for phrase in phrases]


def _search(conn: psycopg.Connection, phrases: list[str], index_version: str, limit: int) -> list[Hit]:
    to_query = _tsqueries(phrases)
    statement = sql.SQL(_SEARCH).format(
        terms=sql.SQL(", ").join(sql.SQL("({}, {})").format(sql.Literal(phrase), tsquery)
                                 for phrase, tsquery in zip(phrases, to_query)),
        any_query=sql.SQL(" || ").join(to_query),
    )
    rows = conn.execute(statement, {"version": index_version, "options": EXCERPT_OPTIONS, "top_k": limit}).fetchall()
    return [Hit(chunk_id=row[0], document_id=row[1], document_title=row[2], document_version=row[3],
                page=row[4], printed_page=row[5], section=row[6], excerpt=" ".join(row[7].split()),
                score=round(float(row[8]), 4)) for row in rows]


def keyword_search(conn: psycopg.Connection, query: str, index_version: str,
                   top_k: int = MAX_TOP_K) -> tuple[list[str], list[Hit]]:
    """回傳 (拿去查的英文說法, 找到的段落)。問題裡沒有對得上手冊用語的詞，就不查、回空的。"""
    phrases = glossary.expand(query)
    if not phrases:
        return phrases, []
    return phrases, _search(conn, phrases, index_version, min(top_k, MAX_TOP_K))


# ---------- AI 版（第 6 步）用的：候選段落、向量檢索、把選出的段落轉成引用 ----------

def keyword_candidates(conn: psycopg.Connection, phrases: list[str], index_version: str, limit: int) -> list[Hit]:
    """跟規則版同一個全文檢索，但多取一些段落當候選（交給 reranker 重新排序），不受前 5 段的限制。"""
    return _search(conn, phrases, index_version, limit) if phrases else []


def dense_search(conn: psycopg.Connection, vector: str, index_version: str, limit: int) -> list[tuple[str, float]]:
    """向量檢索：跟問題的向量最接近的段落（cosine 相似度，1 最像）。vector 是 index.vector_literal 的格式。"""
    rows = conn.execute(
        "SELECT chunk_id, 1 - (embedding <=> %(vector)s::vector) AS similarity FROM knowledge_chunk_embeddings "
        "WHERE index_version = %(version)s ORDER BY embedding <=> %(vector)s::vector, chunk_id LIMIT %(limit)s",
        {"vector": vector, "version": index_version, "limit": limit}).fetchall()
    return [(row[0], float(row[1])) for row in rows]


def chunk_texts(conn: psycopg.Connection, index_version: str, chunk_ids: list[str]) -> dict[str, str]:
    rows = conn.execute("SELECT chunk_id, text FROM knowledge_chunks WHERE index_version = %s AND chunk_id = ANY(%s)",
                        (index_version, chunk_ids)).fetchall()
    return dict(rows)


def load_hits(conn: psycopg.Connection, index_version: str, scored: list[tuple[str, float]],
              phrases: list[str]) -> list[Hit]:
    """
    依 scored 的順序，把段落轉成引用（文件、頁碼、章節、摘錄、分數）。
    有英文說法時，摘錄挑跟說法最相關的句子；沒有時取開頭。
    """
    if not scored:
        return []
    headline = (sql.SQL("ts_headline('english', c.text, {}, %(options)s)").format(sql.SQL(" || ").join(_tsqueries(phrases)))
                if phrases else sql.SQL("array_to_string((regexp_split_to_array(c.text, '\\s+'))[1:45], ' ')"))
    statement = sql.SQL(
        "SELECT c.chunk_id, c.document_id, d.title, d.document_version, c.page, c.printed_page, c.section, {} "
        "FROM knowledge_chunks c JOIN knowledge_documents d USING (document_id) "
        "WHERE c.index_version = %(version)s AND c.chunk_id = ANY(%(ids)s)").format(headline)
    rows = {row[0]: row for row in conn.execute(
        statement, {"version": index_version, "ids": [chunk_id for chunk_id, _ in scored],
                    "options": EXCERPT_OPTIONS}).fetchall()}
    return [Hit(chunk_id=chunk_id, document_id=rows[chunk_id][1], document_title=rows[chunk_id][2],
                document_version=rows[chunk_id][3], page=rows[chunk_id][4], printed_page=rows[chunk_id][5],
                section=rows[chunk_id][6], excerpt=" ".join(rows[chunk_id][7].split()), score=round(score, 4))
            for chunk_id, score in scored if chunk_id in rows]


def citation(number: int, hit: Hit, index_version: str) -> dict:
    """
    一筆引用（回應的 evidence）：citation_id 是 C1、C2……；source_url 開得到那一段原文（不是文件首頁），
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
