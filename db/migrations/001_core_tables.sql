-- 001：共用核心資料表（docs/06 第 6 節）
--
-- 規則：
-- - 資料表只能用 migration 修改：要改就新增一個編號更大的 .sql 檔（例如 002_...），不要改已經執行過的檔案。
-- - 各模組自己的細節欄位，先放在 data（JSONB，可以放任意欄位）；之後由各模組 owner 用新的 migration 補正式欄位。
-- - 大型檔案（圖片、PDF、模型）不放進資料庫，只存位置、SHA-256、版本和來源。

-- M4 查手冊的向量搜尋（pgvector）。向量欄位的長度看 M4 選的 embedding 模型，由 M4 owner 之後建表時決定。
CREATE EXTENSION IF NOT EXISTS vector;

-- 案件：流程狀態只有這一份（docs/05 第 4.1 節）
CREATE TABLE cases (
    case_id     UUID PRIMARY KEY,
    state       TEXT NOT NULL CHECK (state IN (
                    'INTAKE_DRAFT', 'NEEDS_INFORMATION', 'PENDING_ANALYSIS', 'PENDING_SUPERVISOR_APPROVAL',
                    'APPROVED', 'REJECTED', 'ASSIGNED', 'IN_PROGRESS', 'PENDING_VERIFICATION', 'CLOSED')),
    reporter_id TEXT,
    site_code   TEXT,
    version     INTEGER NOT NULL DEFAULT 1,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- M1：報修對話整理出來的欄位（docs/01 第 4.2 節）
CREATE TABLE case_inputs (
    case_input_id UUID PRIMARY KEY,
    case_id       UUID NOT NULL REFERENCES cases (case_id),
    version       INTEGER NOT NULL DEFAULT 1,
    data          JSONB NOT NULL DEFAULT '{}',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- M2：上傳的圖片。檔案本身存在硬碟，這裡只存位置和雜湊（docs/02 第 5.1 節）
CREATE TABLE evidence (
    evidence_id  UUID PRIMARY KEY,
    case_id      UUID NOT NULL REFERENCES cases (case_id),
    file_path    TEXT NOT NULL,
    sha256       TEXT NOT NULL,
    content_type TEXT,
    created_by   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- M2：OCR 結果。模型的原始結果保留，人工修正另外記，不覆蓋（docs/02 第 5.5 節）
CREATE TABLE ocr_results (
    ocr_result_id UUID PRIMARY KEY,
    evidence_id   UUID NOT NULL REFERENCES evidence (evidence_id),
    case_id       UUID NOT NULL REFERENCES cases (case_id),
    model_version TEXT NOT NULL,
    review_status TEXT NOT NULL DEFAULT 'unreviewed',
    data          JSONB NOT NULL DEFAULT '{}',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- M3：故障分析（docs/03）
CREATE TABLE fault_analyses (
    fault_analysis_id UUID PRIMARY KEY,
    case_id           UUID NOT NULL REFERENCES cases (case_id),
    label             TEXT,
    confidence        DOUBLE PRECISION CHECK (confidence BETWEEN 0 AND 1),
    low_confidence    BOOLEAN NOT NULL DEFAULT false,
    model_version     TEXT NOT NULL,
    data              JSONB NOT NULL DEFAULT '{}',
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- M4：手冊文件。PDF 本體不放進資料庫，只存來源、版本、雜湊與授權（docs/06 第 6 節）
CREATE TABLE knowledge_documents (
    document_id      TEXT PRIMARY KEY,
    title            TEXT NOT NULL,
    document_version TEXT NOT NULL,
    source_url       TEXT,
    sha256           TEXT NOT NULL,
    license_note     TEXT,
    downloaded_at    DATE,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- M4：回答引用了手冊的哪一段（docs/04）
CREATE TABLE citations (
    citation_id         UUID PRIMARY KEY,
    case_id             UUID NOT NULL REFERENCES cases (case_id),
    knowledge_answer_id UUID NOT NULL,
    document_id         TEXT NOT NULL REFERENCES knowledge_documents (document_id),
    page                INTEGER,
    section             TEXT,
    chunk_id            TEXT,
    excerpt             TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- M5：工單。一個案件只有一張，由 UNIQUE 直接擋下第二張（docs/05 第 5.3 節）
CREATE TABLE work_orders (
    work_order_id UUID PRIMARY KEY,
    case_id       UUID NOT NULL UNIQUE REFERENCES cases (case_id),
    version       INTEGER NOT NULL DEFAULT 1,
    created_by    TEXT NOT NULL,
    data          JSONB NOT NULL DEFAULT '{}',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 案件狀態的每一次改變
CREATE TABLE state_transitions (
    transition_id UUID PRIMARY KEY,
    case_id       UUID NOT NULL REFERENCES cases (case_id),
    from_state    TEXT,
    to_state      TEXT NOT NULL,
    action        TEXT NOT NULL,
    actor_id      TEXT NOT NULL,
    role          TEXT NOT NULL,
    request_id    TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 稽核紀錄：誰、什麼時候、根據哪些版本、做了什麼（docs/06 第 3 節、docs/05 第 5.6 節）
CREATE TABLE audit_logs (
    audit_event_id UUID PRIMARY KEY,
    case_id        UUID REFERENCES cases (case_id),
    module         TEXT NOT NULL,
    action         TEXT NOT NULL,
    actor_id       TEXT NOT NULL,
    role           TEXT NOT NULL,
    before         JSONB,
    after          JSONB,
    request_id     TEXT,
    correlation_id TEXT,
    data           JSONB NOT NULL DEFAULT '{}',
    previous_hash  TEXT,
    event_hash     TEXT NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 稽核紀錄只能新增：修改、刪除、清空都直接擋下
CREATE FUNCTION forbid_audit_log_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '稽核紀錄只能新增，不能修改或刪除';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER audit_logs_no_update_or_delete
    BEFORE UPDATE OR DELETE ON audit_logs
    FOR EACH ROW EXECUTE FUNCTION forbid_audit_log_change();

CREATE TRIGGER audit_logs_no_truncate
    BEFORE TRUNCATE ON audit_logs
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_audit_log_change();

-- 用了哪些模型（docs/11 第 8 節）；10/25 的 release 會用它鎖定版本
CREATE TABLE model_registry (
    model_id      TEXT PRIMARY KEY,
    role          TEXT NOT NULL CHECK (role IN ('active', 'backup', 'retired')),
    digest        TEXT,
    modules       TEXT[] NOT NULL DEFAULT '{}',
    notes         TEXT,
    registered_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
