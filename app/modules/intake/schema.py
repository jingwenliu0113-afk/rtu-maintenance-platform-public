"""
M1 報修草稿的固定格式（docs/01 第 4、5.3 節；G2：凍結欄位字典與 JSON Schema）。

API 回應 data 的格式用 pydantic 定義，JSON Schema 由它產生，寫在 schema/intake_draft.schema.json：

    python -m app.modules.intake.schema        重新產生 JSON Schema 檔（欄位改了要重跑、一起提交）

評估時「JSON Schema 有效率」就是用 validate_data 檢查每一個回應（docs/01 第 9 節）。
欄位有破壞性變更時 schema_version 要升版，並經組長核准（docs/01 第 4.1 節）。
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

SCHEMA_FILE = Path(__file__).resolve().parent / "schema" / "intake_draft.schema.json"

FieldName = Literal["site_code", "asset_id", "asset_description", "symptom_summary", "observed_at",
                    "impact_level", "safety_concern"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IntakeFields(_Strict):
    """docs/01 第 4.2 節的必要業務欄位。"""
    site_code: Literal["TY-PLANT-01", "TY-OFFICE-01", "TC-WH-01"] | None = Field(
        description="場域代碼，只能是名冊裡的；還不知道是 null")
    asset_id: str | None = Field(pattern=r"^RTU-(0[1-9]|10)$", description="設備編號，只能是名冊裡的 RTU-01～RTU-10")
    asset_description: str | None = Field(max_length=200, description="asset_id 不明時，供人工辨識的設備描述")
    symptom_summary: str | None = Field(max_length=300, description="報修人觀察到的現象（原話），不含診斷")
    observed_at: datetime | None = Field(description="開始時間；無法確認時是 null")
    observed_at_unknown: bool = Field(description="observed_at 是 null 時為 true")
    impact_level: Literal["none", "low", "medium", "high", "unknown"] | None
    safety_concern: bool | None = Field(description="安全疑慮；還沒確認是 null")
    evidence_ids: list[str] = Field(description="M2 建立的證據識別碼")
    reporter_id: str | None = Field(description="來自登入身分，不由規則或模型推測；從 LINE 開始、還沒綁定時是 null")


class Source(_Strict):
    message_id: str
    quote: str = Field(min_length=1, description="原訊息裡的原文")


class ConflictValue(_Strict):
    value: Any
    message_id: str
    quote: str


class Conflict(_Strict):
    field: FieldName
    values: list[ConflictValue] = Field(min_length=2)


class ManualOverride(_Strict):
    value: Any
    previous_value: Any
    actor_id: str
    role: str


class Flagged(_Strict):
    message_id: str
    quote: str
    field: str | None = None
    value: str | None = None
    reason: str | None = None
    type: str | None = None


class SafetyAlert(_Strict):
    level: Literal["danger", "warning"]
    message: str


class TranscriptTurn(_Strict):
    message_id: str
    text: str
    sent_at: datetime
    question: str | None
    question_field: str | None


class IntakeDraftData(_Strict):
    """M1 報修端點回應的 data（docs/01 第 5.3 節的範例，加上頁面要用的欄位）。"""
    intake_id: str
    intake_status: Literal["collecting", "ready_to_submit", "needs_information", "submitted"]
    case_code: str = Field(pattern=r"^[2-9A-HJKMNP-Z]{6}$")
    case_state: Literal["INTAKE_DRAFT", "NEEDS_INFORMATION", "PENDING_ANALYSIS", "PENDING_SUPERVISOR_APPROVAL",
                        "APPROVED", "REJECTED", "ASSIGNED", "IN_PROGRESS", "PENDING_VERIFICATION", "CLOSED"]
    schema_version: Literal["1.0"]
    fields: IntakeFields
    missing_fields: list[FieldName]
    conflicts: list[Conflict]
    next_question: str | None
    next_question_field: FieldName | None
    field_confidence: dict[FieldName, float]
    field_sources: dict[FieldName, list[Source]]
    manual_overrides: dict[str, ManualOverride]
    observed_at_precision: Literal["hour", "day", "approx", "manual"] | None
    safety_alert: SafetyAlert | None
    rejected_values: list[Flagged]
    security_flags: list[Flagged]
    extraction_failures: list[Flagged]
    exhausted_fields: list[FieldName]
    submit_blockers: list[str]
    notices: list[str]
    transcript: list[TranscriptTurn]


def validate_data(data: dict[str, Any]) -> list[str]:
    """檢查一份回應 data 合不合格式。合格回傳空清單，不合格回傳哪裡錯（不含使用者原文）。"""
    try:
        IntakeDraftData.model_validate(data)
    except ValidationError as exc:
        return [f"{'.'.join(str(part) for part in error['loc'])}: {error['type']}" for error in exc.errors()]
    for name, sources in data["field_sources"].items():
        if data["fields"].get(name) is not None and not sources:
            return [f"field_sources.{name}: 有值但沒有原文出處"]
    return []


def render() -> str:
    schema = IntakeDraftData.model_json_schema()
    schema["$id"] = "https://github.com/jingwenliu0113-afk/rtu-maintenance-platform/app/modules/intake/schema/intake_draft.schema.json"
    schema["title"] = "M1 報修草稿（intake draft）schema_version 1.0"
    return json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    SCHEMA_FILE.parent.mkdir(parents=True, exist_ok=True)
    SCHEMA_FILE.write_text(render(), encoding="utf-8", newline="\n")
    print(f"已更新 {SCHEMA_FILE.name}")
