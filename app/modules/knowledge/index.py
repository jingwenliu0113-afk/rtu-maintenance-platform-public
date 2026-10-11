"""
把切好的段落寫進共用的 PostgreSQL，建立可以搜尋的索引（M4 第 4 步；docs/04 第 5 節）

先切好段落（python -m app.modules.knowledge.ingest.build_chunks），再執行（在 rtu-maintenance-platform 資料夾裡）：

    python -m app.modules.knowledge.index

API 的 POST /api/v1/knowledge/reindex（只有 Demo 管理）做的是同一件事。

建索引前會先核對，任何一項不對就停下來，不會寫進資料庫：
1. 段落裡的每一份文件，在清冊（document_manifest.csv）都是 index_approved=true（組長確認過授權與內容）；
2. 切段落時用的 PDF（rag_manifest.yaml 記的 SHA-256）跟清冊記的一樣；
3. 段落檔（chunks.jsonl）的整組雜湊跟 rag_manifest.yaml 記的一樣，每段原文的雜湊也對得上。

索引版本號：同一組段落、同一個 embedding 模型永遠是同一個版本號；段落或模型一變就是新版本，
舊版本的段落留在資料庫裡（舊回答的引用才開得回原文）。同一時間只有一個版本在使用中。
- rtu-kb-v2-{(整組段落雜湊＋embedding 模型與 commit) 的雜湊前 8 碼}：第 6 步起，rag_manifest.yaml 記了 embedding 模型；
- rtu-kb-v1-{整組段落雜湊的前 8 碼}：沒有 embedding（第 4、5 步，只有全文檢索）。

第 6 步起，建索引時也替每段算 embedding 向量（app/modules/knowledge/models.py），存進 knowledge_chunk_embeddings。
這台電腦沒裝模型套件或模型檔時，照樣建好全文檢索的索引，只是沒有向量（AI 版會退回規則版）；
之後裝好再執行一次，會補上缺的向量。正式的向量以正式 Mac 算的為準（跟段落一樣）。
"""

import csv
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import psycopg
import yaml
from psycopg.types.json import Jsonb

from app.common import db
from app.modules.knowledge import models

ROOT = Path(__file__).resolve().parents[3]
RELEASE_DIR = ROOT / "data_factory" / "releases" / "draft-v001" / "m4"
DEFAULT_CHUNKS = ROOT / "data_factory" / "work" / "m4_chunks" / "chunks.jsonl"


class IndexSourceError(ValueError):
    """建索引的來源不齊或對不上（訊息寫怎麼修）。"""


def index_version_for(chunk_set_sha256: str, embedding: dict[str, Any] | None = None) -> str:
    """索引版本號。embedding 是 rag_manifest.yaml 的 embedding 欄（模型與 commit）；換模型就是新版本。"""
    if not embedding:
        return f"rtu-kb-v1-{chunk_set_sha256[:8]}"
    key = f"{chunk_set_sha256}|{embedding['model']}@{embedding['revision']}"
    return f"rtu-kb-v2-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:8]}"


def chunk_set_sha256(chunks: list[dict[str, Any]]) -> str:
    """跟 build_chunks 算法一樣：ID 或內容改了任何一段，這個值就不一樣。"""
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(f"{chunk['chunk_id']} {chunk['sha256']}\n".encode("utf-8"))
    return digest.hexdigest()


def load_sources(chunks_path: Path, release_dir: Path) -> tuple[list[dict], dict[str, dict], dict]:
    """讀段落、清冊、rag_manifest，並做建索引前的核對。回傳 (段落, 要用到的清冊列, rag_manifest)。"""
    if not chunks_path.is_file():
        raise IndexSourceError(f"找不到段落檔 {chunks_path.name}：請先執行 python -m app.modules.knowledge.ingest.build_chunks")
    with chunks_path.open(encoding="utf-8") as handle:
        chunks = [json.loads(line) for line in handle if line.strip()]
    if not chunks:
        raise IndexSourceError("段落檔是空的")
    with (release_dir / "rag_manifest.yaml").open(encoding="utf-8") as handle:
        rag_manifest = yaml.safe_load(handle)
    with (release_dir / "document_manifest.csv").open(encoding="utf-8", newline="") as handle:
        manifest = {row["document_id"]: row for row in csv.DictReader(handle)}

    for chunk in chunks:
        if hashlib.sha256(chunk["text"].encode("utf-8")).hexdigest() != chunk["sha256"]:
            raise IndexSourceError(f"段落 {chunk['chunk_id']} 的原文跟雜湊對不上：請重新執行 build_chunks")
    if chunk_set_sha256(chunks) != rag_manifest["chunk_set_sha256"]:
        raise IndexSourceError("段落檔跟 rag_manifest.yaml 記的不一樣：請重新執行 build_chunks，再一起提交")
    embedding = rag_manifest.get("embedding")
    if embedding and (embedding.get("model"), embedding.get("revision")) != (
            models.EMBEDDING.repo_id, models.EMBEDDING.revision):
        raise IndexSourceError("rag_manifest.yaml 記的 embedding 模型跟程式（models.py）不一樣：請重新執行 build_chunks")

    chunked_from = {item["document_id"]: item["sha256"] for item in rag_manifest["documents"]}
    documents = {}
    for document_id in dict.fromkeys(chunk["document_id"] for chunk in chunks):
        row = manifest.get(document_id)
        if row is None:
            raise IndexSourceError(f"{document_id} 不在文件清冊裡，不能建索引")
        if row["index_approved"] != "true":
            raise IndexSourceError(f"{document_id} 還沒核准建索引（清冊的 index_approved 不是 true），請組長確認")
        if chunked_from.get(document_id) != row["sha256"]:
            raise IndexSourceError(f"{document_id} 切段落時用的 PDF 跟清冊記的不一樣：請重新下載、重新切段落")
        documents[document_id] = row
    return chunks, documents, rag_manifest


def build_index(actor_id: str, chunks_path: Path | None = None, release_dir: Path | None = None,
                conn: psycopg.Connection | None = None) -> dict[str, Any]:
    """
    建索引並設為使用中。同一組段落已經建過的話，不重複寫入，只把它設為使用中（缺的向量會補上）。
    沒指定路徑就用 DEFAULT_CHUNKS、RELEASE_DIR。
    回傳 {"index_version", "created", "chunk_count", "documents", "embeddings"}；
    embeddings 是 {"status": "ok"／"skipped"／"none", "added", "total", "reason"}。
    """
    chunks, documents, rag_manifest = load_sources(chunks_path or DEFAULT_CHUNKS, release_dir or RELEASE_DIR)
    version = index_version_for(rag_manifest["chunk_set_sha256"], rag_manifest.get("embedding"))
    if conn is None:
        with db.connect() as own_conn, own_conn.transaction():
            return _write(own_conn, actor_id, version, chunks, documents, rag_manifest)
    return _write(conn, actor_id, version, chunks, documents, rag_manifest)


def _write(conn: psycopg.Connection, actor_id: str, version: str, chunks: list[dict], documents: dict[str, dict],
           rag_manifest: dict) -> dict[str, Any]:
    # 同時有兩個人重建索引時，一個做完另一個才開始
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('knowledge_index'))")
    for row in documents.values():
        conn.execute(
            "INSERT INTO knowledge_documents (document_id, title, document_version, source_url, sha256, license_note, "
            "downloaded_at) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (document_id) DO UPDATE SET "
            "title = EXCLUDED.title, document_version = EXCLUDED.document_version, source_url = EXCLUDED.source_url, "
            "sha256 = EXCLUDED.sha256, license_note = EXCLUDED.license_note, downloaded_at = EXCLUDED.downloaded_at",
            (row["document_id"], row["title"], row["document_version"], row["download_url"] or None, row["sha256"],
             row["license_review"] or None, row["downloaded_at"] or None))

    created = conn.execute("SELECT 1 FROM knowledge_index_versions WHERE index_version = %s",
                           (version,)).fetchone() is None
    if created:
        conn.execute(
            "INSERT INTO knowledge_index_versions (index_version, chunk_set_sha256, chunker, chunk_count, manifest, "
            "created_by) VALUES (%s, %s, %s, %s, %s, %s)",
            (version, rag_manifest["chunk_set_sha256"], rag_manifest["chunking"]["chunker"], len(chunks),
             Jsonb(rag_manifest), actor_id))
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO knowledge_chunks (index_version, chunk_id, document_id, page, printed_page, ordinal, "
                "section, heading_path, chapter, locator, text, sha256) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [(version, chunk["chunk_id"], chunk["document_id"], chunk["page"], chunk["printed_page"],
                  chunk["ordinal"], chunk["section"], chunk["heading_path"], chunk["chapter"], chunk["locator"],
                  chunk["text"], chunk["sha256"]) for chunk in chunks])
    conn.execute("UPDATE knowledge_index_versions SET is_active = false WHERE is_active AND index_version <> %s",
                 (version,))
    conn.execute("UPDATE knowledge_index_versions SET is_active = true WHERE index_version = %s", (version,))
    embeddings = _write_embeddings(conn, version) if rag_manifest.get("embedding") else {
        "status": "none", "added": 0, "total": 0, "reason": "rag_manifest.yaml 沒有 embedding（只有全文檢索）"}
    return {"index_version": version, "created": created, "chunk_count": len(chunks),
            "documents": sorted(documents), "embeddings": embeddings}


def _write_embeddings(conn: psycopg.Connection, version: str) -> dict[str, Any]:
    """替這個版本還沒有向量的段落算 embedding。模型不能用就跳過（全文檢索照樣能用），回傳原因。"""
    missing = conn.execute(
        "SELECT c.chunk_id, c.text FROM knowledge_chunks c WHERE c.index_version = %s AND NOT EXISTS ("
        "SELECT 1 FROM knowledge_chunk_embeddings e WHERE e.index_version = c.index_version AND e.chunk_id = c.chunk_id) "
        "ORDER BY c.chunk_id", (version,)).fetchall()
    total = conn.execute("SELECT count(*) FROM knowledge_chunks WHERE index_version = %s", (version,)).fetchone()[0]
    if not missing:
        return {"status": "ok", "added": 0, "total": total, "reason": None}
    try:
        encoder = models.embedder()
    except models.ModelUnavailable as error:
        return {"status": "skipped", "added": 0, "total": total, "reason": error.message}
    added = 0
    for start in range(0, len(missing), 64):
        batch = missing[start:start + 64]
        vectors = encoder.encode([text for _, text in batch])
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO knowledge_chunk_embeddings (index_version, chunk_id, embedding) VALUES (%s, %s, %s::vector)",
                [(version, chunk_id, vector_literal(vector)) for (chunk_id, _), vector in zip(batch, vectors)])
        added += len(batch)
    return {"status": "ok", "added": added, "total": total, "reason": None}


def vector_literal(vector: list[float]) -> str:
    """pgvector 的文字格式：[0.1,0.2,…]（維度不對時，資料庫會拒絕）。"""
    return "[" + ",".join(f"{float(value):.7g}" for value in vector) + "]"


def embedding_coverage(conn: psycopg.Connection, version: str) -> tuple[int, int]:
    """(有向量的段數, 總段數)：兩個一樣才能用 AI 版的向量檢索。"""
    return conn.execute(
        "SELECT (SELECT count(*) FROM knowledge_chunk_embeddings WHERE index_version = %s), "
        "(SELECT count(*) FROM knowledge_chunks WHERE index_version = %s)", (version, version)).fetchone()


def active_version(conn: psycopg.Connection) -> str | None:
    """目前使用中的索引版本；還沒建過索引就是 None。"""
    row = conn.execute("SELECT index_version FROM knowledge_index_versions WHERE is_active").fetchone()
    return row[0] if row else None


def main() -> int:
    try:
        result = build_index("m4_owner_cli")
    except IndexSourceError as error:
        print(f"沒有完成：{error}", file=sys.stderr)
        return 1
    except RuntimeError as error:  # 還沒設定 DATABASE_URL
        print(f"沒有完成：{error}", file=sys.stderr)
        return 1
    action = "建立" if result["created"] else "已經有了，改設為使用中"
    print(f"索引 {result['index_version']}：{action}，{result['chunk_count']} 段，文件 {len(result['documents'])} 份")
    embeddings = result["embeddings"]
    if embeddings["status"] == "ok":
        print(f"向量：{embeddings['total']} 段都有（這次新算 {embeddings['added']} 段）")
    else:
        print(f"向量：沒有算（{embeddings['reason']}）；AI 版會退回規則版")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
