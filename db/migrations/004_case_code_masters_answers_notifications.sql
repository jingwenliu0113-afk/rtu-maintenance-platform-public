-- 004：組員第 1 週要用的共用欄位與資料表（組長；docs/00：共用資料表分工後 3 天凍結，所以分工前補齊）
--
-- 1. 案件代碼 cases.case_code（docs/01 第 4.1 節）：LINE 上顯示的短代碼，M1 建立案件時產生，格式由 M1 決定。
--    不能從代碼推回 case_id、地點或設備。沒經過 M1 建立的案件（測試、展示）可以沒有代碼。
-- 2. 地點與設備名冊 sites、assets（docs/01 第 4.2 節）：報修的 site_code、asset_id 一定要在名冊裡。
--    由 M1 的檢查程式對照：沒登錄的一律拒絕，不猜最接近的設備。名冊的內容放在 db/seed.sql。
-- 3. M4 的回答 knowledge_answers（docs/04 第 4.2 節）：citations 的 knowledge_answer_id 從此一定要指到真的回答。
-- 4. 通知 notifications（docs/05 第 8 節、docs/06 第 7 節）：M5 產生、M1 的 LINE 功能發送。
--    送到 LINE 的只有三格：案件代碼、簡化狀態、內部連結。沒有欄位可以放設備細節、故障描述或照片。

ALTER TABLE cases ADD COLUMN case_code TEXT UNIQUE CHECK (btrim(case_code) <> '');
-- 讓通知可以檢查「代碼是這個案件自己的」（見第 4 點）
ALTER TABLE cases ADD CONSTRAINT cases_case_id_case_code_key UNIQUE (case_id, case_code);

CREATE TABLE sites (
    site_code TEXT PRIMARY KEY,
    site_name TEXT NOT NULL
);

-- 設備編號在不同地點會重複（每個地點都有 RTU-01），所以用「地點＋設備編號」當鍵
CREATE TABLE assets (
    site_code TEXT NOT NULL REFERENCES sites (site_code),
    asset_id  TEXT NOT NULL,
    PRIMARY KEY (site_code, asset_id)
);

-- M4 的回答。其他細節（retrieval、confidence、warnings……）先放在 data，M4 之後可以用新的 migration 補正式欄位
CREATE TABLE knowledge_answers (
    knowledge_answer_id UUID PRIMARY KEY,
    case_id             UUID NOT NULL REFERENCES cases (case_id),
    query               TEXT NOT NULL CHECK (btrim(query) <> ''),
    answer              TEXT,
    answer_status       TEXT NOT NULL CHECK (answer_status IN (
                            'grounded', 'insufficient_evidence', 'conflicting_sources', 'blocked_input')),
    refusal_reason      TEXT,
    model_version       TEXT NOT NULL,
    index_version       TEXT,
    data                JSONB NOT NULL DEFAULT '{}',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (knowledge_answer_id, case_id),
    -- 不是 grounded（證據不夠、文件衝突、擋下的輸入）一定要寫原因
    CHECK (answer_status = 'grounded' OR (refusal_reason IS NOT NULL AND btrim(refusal_reason) <> ''))
);

-- 引用要掛在同一個案件、真的存在的回答底下（別的案件的回答不會混進來）
ALTER TABLE citations ADD FOREIGN KEY (knowledge_answer_id, case_id)
    REFERENCES knowledge_answers (knowledge_answer_id, case_id);

-- 要送的通知（待寄信件籃）：M5 放進來，M1 的 LINE 功能拿去送，送完更新送達狀態
CREATE TABLE notifications (
    notification_id UUID PRIMARY KEY,
    case_id         UUID NOT NULL,
    -- 下面三格是送到 LINE 的全部內容
    case_code       TEXT NOT NULL,
    status_label    TEXT NOT NULL CHECK (btrim(status_label) <> ''),
    link            TEXT NOT NULL CHECK (btrim(link) <> ''),
    -- 送達狀態：待送 queued、已送 sent、未送達 failed（之後可以重試）
    delivery_status TEXT NOT NULL DEFAULT 'queued' CHECK (delivery_status IN ('queued', 'sent', 'failed')),
    attempts        INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- 代碼一定是這個案件自己的：不會把 A 案的狀態，用 B 案的代碼送給 B 案的報修者
    FOREIGN KEY (case_id, case_code) REFERENCES cases (case_id, case_code)
);
