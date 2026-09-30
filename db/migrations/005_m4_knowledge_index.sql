-- 005：M4 查手冊的段落索引（docs/04 第 5 節；M4 第 4 步。組長 2026-09-30 同意新增）
--
-- 1. 索引版本 knowledge_index_versions：同一組段落（chunk_set_sha256 一樣）只有一個版本號；
--    文件或切法一變就是新版本，不原地覆蓋舊版（docs/04 第 5 節）。同一時間只有一個版本在使用中（is_active）。
-- 2. 段落 knowledge_chunks：手冊原文與頁碼、章節；全文檢索欄位 tsv 由資料庫自動產生（英文斷詞，章節的權重比正文高）。
--    舊版本的段落留著：舊回答的引用才開得回原文。
--    向量欄位（pgvector）等第 6 步選定 embedding 模型、知道維度後，再用新的 migration 補。

CREATE TABLE knowledge_index_versions (
    index_version    TEXT PRIMARY KEY,
    chunk_set_sha256 TEXT NOT NULL UNIQUE,
    chunker          TEXT NOT NULL,
    chunk_count      INTEGER NOT NULL CHECK (chunk_count > 0),
    manifest         JSONB NOT NULL DEFAULT '{}',  -- 建索引當下的 rag_manifest.yaml 內容
    is_active        BOOLEAN NOT NULL DEFAULT false,
    created_by       TEXT NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 同一時間只有一個版本在使用中
CREATE UNIQUE INDEX knowledge_index_versions_one_active ON knowledge_index_versions (is_active) WHERE is_active;

CREATE TABLE knowledge_chunks (
    index_version TEXT NOT NULL REFERENCES knowledge_index_versions (index_version),
    chunk_id      TEXT NOT NULL,
    document_id   TEXT NOT NULL REFERENCES knowledge_documents (document_id),
    page          INTEGER NOT NULL CHECK (page >= 1),  -- PDF 實際頁碼
    printed_page  INTEGER,                              -- 手冊上印的頁碼
    ordinal       INTEGER NOT NULL CHECK (ordinal >= 1),
    section       TEXT,
    heading_path  TEXT[] NOT NULL DEFAULT '{}',
    chapter       TEXT,
    locator       TEXT NOT NULL,
    text          TEXT NOT NULL CHECK (btrim(text) <> ''),
    sha256        TEXT NOT NULL,
    tsv           tsvector GENERATED ALWAYS AS (
                      setweight(to_tsvector('english', coalesce(section, '')), 'A') ||
                      setweight(to_tsvector('english', text), 'B')) STORED,
    PRIMARY KEY (index_version, chunk_id)
);

CREATE INDEX knowledge_chunks_tsv ON knowledge_chunks USING GIN (tsv);
CREATE INDEX knowledge_chunks_document_page ON knowledge_chunks (document_id, page);
