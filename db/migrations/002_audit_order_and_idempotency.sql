-- 002：共用的稽核紀錄排序與防重複送出（五個模組都可以用）

-- 稽核紀錄加上流水號：同一個時間點寫了好幾筆時，順序也不會亂（雜湊鏈要照順序接）
ALTER TABLE audit_logs ADD COLUMN sequence_no BIGINT GENERATED ALWAYS AS IDENTITY;
CREATE INDEX audit_logs_case_order ON audit_logs (case_id, sequence_no);

-- 防重複送出（Idempotency-Key，docs/06 第 5.1 節）：
-- 同一個人用同一個 key 重送，直接回傳第一次的結果；同一個 key 換了內容就拒絕。
CREATE TABLE idempotency_keys (
    actor_id        TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    fingerprint     TEXT NOT NULL,  -- 請求內容的雜湊，用來判斷是不是「同一個請求」
    status_code     INTEGER,
    response        JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (actor_id, idempotency_key)
);
