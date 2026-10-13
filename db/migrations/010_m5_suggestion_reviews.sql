-- M5 主管逐案審核（2026-10-13，組長 10/12、10/13 決定）：組長當主管，用同一套判準審規則版和 AI 版的建議，
-- 記下真的改了哪些欄位和理由，算「需要人工修改的欄位比例」（docs/05 第 9 節）。
-- - 一份建議審一次（decision_suggestion_id 唯一）；改了哪些欄位由伺服器比對算出（changed_fields，空的＝沒改，沒改也留紀錄）
-- - edited：改過的欄位改成什麼；reasons：每個改過的欄位的理由；note：其他說明（沒改時可以寫）
-- - 只能新增，不能修改或刪除（跟 M2 人工覆核紀錄一樣）
CREATE TABLE suggestion_reviews (
    review_id              UUID PRIMARY KEY,
    decision_suggestion_id UUID NOT NULL UNIQUE REFERENCES decision_suggestions (decision_suggestion_id),
    case_id                UUID NOT NULL REFERENCES cases (case_id),
    reviewer_id            TEXT NOT NULL,
    changed_fields         JSONB NOT NULL,
    edited                 JSONB NOT NULL,
    reasons                JSONB NOT NULL,
    note                   TEXT,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE FUNCTION forbid_suggestion_review_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '主管審核紀錄只能新增，不能修改或刪除';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER suggestion_reviews_no_update_or_delete
    BEFORE UPDATE OR DELETE ON suggestion_reviews
    FOR EACH ROW EXECUTE FUNCTION forbid_suggestion_review_change();
