-- 007：M1 報修受理自己的資料（M1 第 8 步；docs/01 第 4.1 節、第 5.5 節。組長 2026-10-07 同意新增）
--
-- 1. 報修草稿 intake_drafts：還沒送出、或退回補資料時整理到一半的內容（app/modules/intake/draft.py 的
--    IntakeDraft.to_json，一個案件一筆）。送出時，docs/01 第 4.2 節的欄位另外存進共用的 case_inputs
--    （case_input_id 就是這裡的 intake_id），M5 從 case_inputs 讀，不讀這張表。
-- 2. LINE 使用者 intake_line_users：從 LINE 開始的案件是哪個 LINE 使用者建立的，送 M5 的狀態通知要用。
--    LINE 使用者 ID 只存在這張表，不能寫進日誌、稽核紀錄或任何回應（docs/01 第 5.5 節）。
--    channel 分真的 LINE（line）和本機模擬器（line_simulator）：模擬器的案件不會真的推播到 LINE。

CREATE TABLE intake_drafts (
    case_id    UUID PRIMARY KEY REFERENCES cases (case_id),
    intake_id  UUID NOT NULL UNIQUE,
    channel    TEXT NOT NULL CHECK (channel IN ('internal_web', 'line', 'line_simulator')),
    draft      JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE intake_line_users (
    case_id      UUID PRIMARY KEY REFERENCES cases (case_id),
    line_user_id TEXT NOT NULL CHECK (btrim(line_user_id) <> ''),
    channel      TEXT NOT NULL CHECK (channel IN ('line', 'line_simulator')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
