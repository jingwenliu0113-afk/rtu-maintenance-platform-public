-- 008：M2 照片的細節、修訂版號、人工覆核紀錄（docs/02 第 4.2、5.5 節；組長 10/10 回覆第 8 步）
--
-- - evidence.metadata：檔名、大小、寬高、來源、asset_id、photo_kind。原圖仍存檔案，這裡只存描述。
-- - evidence.revision：修訂版號。上傳是 0，每次重新辨識或人工覆核加一（跟 API 的 version 一樣）。
--   SHA-256 只代表原圖，看不出內容有沒有被修正；M5 引用照片時記 revision，才不會核准到舊的資料。
-- - ocr_reviews：人工覆核，一次一列，連到被覆核的那次 OCR。模型的原始結果（ocr_results.data）不改，
--   ocr_results.review_status 跟覆核紀錄、稽核紀錄、修訂版號在同一個交易一起更新。只能新增，不能修改或刪除。
-- - evidence_current：每張照片一列（evidence_id、case_id、revision、data、created_at），給 M5 等後續模組讀「現在的有效值」。
--   只有 confirmed、corrected 才有 effective_result；未覆核、駁回、要求重拍時是 null、needs_human_review 是 true，
--   模型讀到的值只放在 model_result，不會冒充確認過的結果（docs/02 第 5.5 節）。

ALTER TABLE evidence ADD COLUMN metadata JSONB NOT NULL DEFAULT '{}';
ALTER TABLE evidence ADD COLUMN revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0);

-- 重複上傳偵測：同一個案件、同一個原圖雜湊（docs/02 第 10 節）
CREATE INDEX evidence_case_sha256 ON evidence (case_id, sha256);
CREATE INDEX ocr_results_evidence_order ON ocr_results (evidence_id, created_at);

CREATE TABLE ocr_reviews (
    review_id       UUID PRIMARY KEY,
    ocr_result_id   UUID NOT NULL REFERENCES ocr_results (ocr_result_id),
    evidence_id     UUID NOT NULL REFERENCES evidence (evidence_id),
    case_id         UUID NOT NULL REFERENCES cases (case_id),
    decision        TEXT NOT NULL CHECK (decision IN ('confirm', 'correct', 'reject', 'request_recapture')),
    review_status   TEXT NOT NULL CHECK (review_status IN ('confirmed', 'corrected', 'rejected')),
    reviewed_result JSONB,              -- 人工確認或修正後的值；駁回、要求重拍是 null
    reason          TEXT NOT NULL,
    reviewer_id     TEXT NOT NULL,
    role            TEXT NOT NULL,
    revision        INTEGER NOT NULL,   -- 存完這筆之後照片的修訂版號
    request_id      TEXT,
    data            JSONB NOT NULL DEFAULT '{}',   -- 修正值、修改前後、品質狀態等細節
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ocr_reviews_ocr_order ON ocr_reviews (ocr_result_id, revision);

CREATE FUNCTION forbid_ocr_review_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '人工覆核紀錄只能新增，不能修改或刪除';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER ocr_reviews_no_update_or_delete
    BEFORE UPDATE OR DELETE ON ocr_reviews
    FOR EACH ROW EXECUTE FUNCTION forbid_ocr_review_change();

-- 每張照片「最新一次辨識」和「那次辨識最新的覆核」
CREATE VIEW evidence_current AS
SELECT e.evidence_id,
       e.case_id,
       e.revision,
       jsonb_build_object(
           'evidence_id', e.evidence_id,
           'sha256', e.sha256,
           'photo_kind', coalesce(e.metadata ->> 'photo_kind', 'device'),
           'revision', e.revision,
           'ocr_result_id', o.ocr_result_id,
           'model_version', o.model_version,
           'quality_status', o.data -> 'quality_status',
           'review_status', coalesce(o.review_status, 'unreviewed'),
           'model_result', CASE WHEN o.ocr_result_id IS NULL THEN NULL
                                ELSE jsonb_build_object('alarm_code', o.data -> 'alarm_code',
                                                        'readings', o.data -> 'readings') END,
           'effective_result', CASE WHEN o.review_status IN ('confirmed', 'corrected') THEN r.reviewed_result END,
           'value_source', CASE WHEN o.review_status IN ('confirmed', 'corrected') THEN 'human_review'
                                ELSE 'model' END,
           'needs_human_review', coalesce(o.review_status, 'unreviewed') NOT IN ('confirmed', 'corrected'),
           'review_id', r.review_id,
           'reviewed_by', r.reviewer_id,
           'reviewed_at', r.created_at
       ) AS data,
       e.created_at                    -- 照片上傳時間；M5 讀上游紀錄時用它排序（新的在前）
FROM evidence e
LEFT JOIN LATERAL (SELECT * FROM ocr_results WHERE evidence_id = e.evidence_id
                   ORDER BY created_at DESC LIMIT 1) o ON true
LEFT JOIN LATERAL (SELECT * FROM ocr_reviews WHERE ocr_result_id = o.ocr_result_id
                   ORDER BY revision DESC LIMIT 1) r ON true;
