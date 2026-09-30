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


def keyword_search(conn: psycopg.Connection, query: str, index_version: str,
                   top_k: int = MAX_TOP_K) -> tuple[list[str], list[Hit]]:
    """回傳 (拿去查的英文說法, 找到的段落)。問題裡沒有對得上手冊用語的詞，就不查、回空的。"""
    phrases = glossary.expand(query)
    if not phrases:
        return phrases, []
    to_query = [sql.SQL("plainto_tsquery('english', {})").format(sql.Literal(phrase)) for phrase in phrases]
    statement = sql.SQL(_SEARCH).format(
        terms=sql.SQL(", ").join(sql.SQL("({}, {})").format(sql.Literal(phrase), tsquery)
                                 for phrase, tsquery in zip(phrases, to_query)),
        any_query=sql.SQL(" || ").join(to_query),
    )
    rows = conn.execute(statement, {"version": index_version, "options": EXCERPT_OPTIONS,
                                    "top_k": min(top_k, MAX_TOP_K)}).fetchall()
    return phrases, [Hit(chunk_id=row[0], document_id=row[1], document_title=row[2], document_version=row[3],
                         page=row[4], printed_page=row[5], section=row[6], excerpt=" ".join(row[7].split()),
                         score=round(float(row[8]), 4)) for row in rows]
