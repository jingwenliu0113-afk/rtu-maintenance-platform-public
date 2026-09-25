-- 003：M5 工單流程的決策建議（docs/05 第 5.2 節）
-- 規則版（之後是 AI）產生的建議原樣保留；工單草稿用 decision_suggestion_id 引用。

CREATE TABLE decision_suggestions (
    decision_suggestion_id UUID PRIMARY KEY,
    case_id                UUID NOT NULL REFERENCES cases (case_id),
    model_version          TEXT NOT NULL,
    data                   JSONB NOT NULL,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);
