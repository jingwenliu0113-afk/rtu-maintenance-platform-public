-- 展示用的資料（docs/06 第 6 節：可重建的 demo seed 要進版控）
-- 可以重複執行：已經存在的就跳過，不會重複。
-- Demo 帳號寫在 app/common/auth.py，不放資料庫。

-- 展示用的案件
INSERT INTO cases (case_id, state, reporter_id, site_code) VALUES
    ('11111111-1111-4111-8111-000000000001', 'INTAKE_DRAFT',     'reporter_a', 'TPE-01'),
    ('11111111-1111-4111-8111-000000000002', 'PENDING_ANALYSIS', 'reporter_a', 'TPE-01'),
    ('11111111-1111-4111-8111-000000000003', 'PENDING_ANALYSIS', 'reporter_b', 'TPE-02')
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
