-- 006：M4 查手冊的段落向量（docs/04 第 6 節的 pgvector 混合檢索；M4 第 6 步。組長 2026-10-01 同意新增）
--
-- 每個索引版本的每一段，存一個 embedding 向量（BAAI/bge-m3，1024 維，已正規化，用 cosine 距離 <=> 比對）。
-- 索引版本號已經包含 embedding 模型（換模型就是新版本，見 app/modules/knowledge/index.py），所以這裡不另外記模型。
-- 段落只有幾百段，不建向量索引（HNSW／IVFFlat），直接全部比對就夠快。
-- 沒裝 M4 的模型套件（requirements-m4-models.txt）時不會寫向量，AI 版會退回規則版。
--
-- 另外拿掉 005 在 knowledge_index_versions.chunk_set_sha256 上的 UNIQUE：同一組段落換了 embedding 模型就是新的
-- 索引版本（組長 2026-10-01），所以同一組段落可以有好幾個版本；版本號（主鍵）本身已經包含段落和模型。

ALTER TABLE knowledge_index_versions DROP CONSTRAINT knowledge_index_versions_chunk_set_sha256_key;

CREATE TABLE knowledge_chunk_embeddings (
    index_version TEXT NOT NULL,
    chunk_id      TEXT NOT NULL,
    embedding     vector(1024) NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (index_version, chunk_id),
    FOREIGN KEY (index_version, chunk_id) REFERENCES knowledge_chunks (index_version, chunk_id)
);
