-- M3 感測資料入口（2026-11，組長 M3 計畫第 2 項）：CSV 匯入的 RTU 感測資料，主管在案件上按按鈕時，
-- 依設備和時間抓事發前兩小時的資料交給現有的分析流程。只新增這張表，原有的表都不動。
-- - 欄位是 canonical 名稱（docs/03 第 4.2 節）；來源沒有的訊號就是 NULL，不用常數補值
-- - 同一台設備同一個時間只留一筆：重複匯入不覆蓋，回報重複幾筆
-- - is_demo：展示用的模擬資料要標示清楚，不能當準確度，也不放進訓練或評估
CREATE TABLE telemetry_readings (
    reading_id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    site_code             TEXT NOT NULL,
    asset_id              TEXT NOT NULL,
    observed_at           TIMESTAMPTZ NOT NULL,
    outdoor_air_temp_c    DOUBLE PRECISION,
    return_air_temp_c     DOUBLE PRECISION,
    mixed_air_temp_c      DOUBLE PRECISION,
    supply_air_temp_c     DOUBLE PRECISION,
    oa_damper_command_pct DOUBLE PRECISION,
    fan_status            SMALLINT CHECK (fan_status IN (0, 1)),
    cooling_call          SMALLINT CHECK (cooling_call IN (0, 1)),
    economizer_enabled    SMALLINT CHECK (economizer_enabled IN (0, 1)),
    telemetry_dataset_id  TEXT NOT NULL CHECK (btrim(telemetry_dataset_id) <> ''),
    is_demo               BOOLEAN NOT NULL,
    import_batch_id       UUID NOT NULL,
    imported_by           TEXT NOT NULL,
    imported_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (site_code, asset_id) REFERENCES assets (site_code, asset_id),
    UNIQUE (site_code, asset_id, observed_at)
);
