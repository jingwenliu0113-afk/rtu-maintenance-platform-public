-- 展示用的資料（docs/06 第 6 節：可重建的 demo seed 要進版控）
-- 可以重複執行：已經存在的就跳過，不會重複。
-- Demo 帳號寫在 app/common/auth.py，不放資料庫。

-- 地點與設備名冊（跟 M1 的測試資料 data_factory/releases/draft-v001/m1 一致；Golden Case 是桃園辦公室的 RTU-02）
-- 報修的地點、設備一定要在名冊裡（docs/01 第 4.2 節）
INSERT INTO sites (site_code, site_name) VALUES
    ('TY-PLANT-01',  '桃園一廠'),
    ('TY-OFFICE-01', '桃園辦公室'),
    ('TC-WH-01',     '台中倉庫')
ON CONFLICT (site_code) DO NOTHING;

-- 每個地點都有 RTU-01～RTU-10，共 30 台
INSERT INTO assets (site_code, asset_id)
SELECT site_code, 'RTU-' || lpad(number::text, 2, '0')
FROM (VALUES ('TY-PLANT-01'), ('TY-OFFICE-01'), ('TC-WH-01')) AS site (site_code),
     generate_series(1, 10) AS number
ON CONFLICT (site_code, asset_id) DO NOTHING;

-- 展示用的案件
INSERT INTO cases (case_id, state, reporter_id, site_code) VALUES
    ('11111111-1111-4111-8111-000000000001', 'INTAKE_DRAFT',     'reporter_a', 'TY-PLANT-01'),
    ('11111111-1111-4111-8111-000000000002', 'PENDING_ANALYSIS', 'reporter_a', 'TY-PLANT-01'),
    ('11111111-1111-4111-8111-000000000003', 'PENDING_ANALYSIS', 'reporter_b', 'TY-OFFICE-01')
ON CONFLICT (case_id) DO NOTHING;

-- 選型結果（docs/11 第 8 節；digest 照 evaluation/llm_bakeoff/selection/freeze_manifest.json）
INSERT INTO model_registry (model_id, role, digest, modules, notes) VALUES
    ('gemma4:12b-it-q4_K_M', 'active',
     '4eb23ef187e2c5462566d6a1d3bbbc2f1346d0b4327cbb66d58fffbcc9b2b05c', '{M4,M5}',
     '2026-09-23 選定；M1 不用 LLM'),
    ('qwen3.5:9b-q4_K_M', 'backup',
     '6488c96fa5faab64bb65cbd30d4289e20e6130ef535a93ef9a49f42eda893ea7', '{}',
     '備用'),
    ('qwen3:8b-q4_K_M', 'retired',
     '500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41', '{}',
     '淘汰')
ON CONFLICT (model_id) DO NOTHING;
