-- M5 接 M2 照片（2026-10-12，組長審 #86）：evidence_current 加上「人工決定」和「有效品質狀態」。
-- 原本 quality_status 只看機器判讀（OCR 的結果），覆核的人選「要求重拍」時沒有交接到 M5，M5 只能寫「沒有人工確認」。
-- - review_decision：最新那次覆核的人工決定（confirm／correct／reject／request_recapture；還沒覆核是 null）
-- - effective_quality_status：人工要求重拍就是 needs_recapture，其他照機器判讀；quality_status 照舊是機器判讀，不改
-- 只改 data 裡的內容，欄位（evidence_id、case_id、revision、data、created_at）不變；008 已合併不改，用這個 migration 換掉 view。
CREATE OR REPLACE VIEW evidence_current AS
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
           'effective_quality_status', CASE WHEN r.decision = 'request_recapture' THEN to_jsonb('needs_recapture'::text)
                                            ELSE o.data -> 'quality_status' END,
           'review_status', coalesce(o.review_status, 'unreviewed'),
           'review_decision', r.decision,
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
