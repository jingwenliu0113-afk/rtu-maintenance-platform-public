"""
M3 RTU 故障分析 — API 路由

【這是給五個模組抄的範本】
把 tags、網址、module 名稱、請求格式、data 內容換成你自己的就好。

現在回傳的是寫死的假資料（mock），目的是讓整條流程先接得起來。
之後再把 data 裡面換成真的分析結果。
"""

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.common.schemas import SuccessEnvelope

router = APIRouter(prefix="/api/v1", tags=["M3 RTU 故障分析"])


class FaultAnalysisRequest(BaseModel):
    """請求格式照 docs/03 第 4.2 節。缺了必填欄位，會自動回 400 ErrorEnvelope。"""
    telemetry_dataset_id: str
    telemetry_window_id: str
    observations: list[dict[str, Any]] = Field(default_factory=list)
    source_evidence_ids: list[str] = Field(default_factory=list)


# 「建立」型的 POST 成功時回 201 Created（docs/03、04、05 都這樣規定）
@router.post("/cases/{case_id}/fault-analyses", response_model=SuccessEnvelope, status_code=201)
def create_fault_analysis(case_id: str, body: FaultAnalysisRequest) -> SuccessEnvelope:
    """依感測資料判斷 RTU 故障類別。目前回傳固定假資料。"""
    return SuccessEnvelope(
        case_id=case_id,
        module="rtu_fault_analysis",
        status="success",
        data={
            "fault_analysis_id": "00000000-0000-0000-0000-000000000000",
            "telemetry_window_id": body.telemetry_window_id,
            "label": "oa_damper_stuck",
            "low_confidence": False,
            "class_probabilities": {
                "normal": 0.04,
                "oa_damper_stuck": 0.87,
                "incorrect_economizer_setpoint": 0.06,
                "supply_air_temperature_sensor_bias": 0.03,
            },
        },
        confidence=0.87,
        # evidence 除了 type、id，可以再加自己模組的欄位（這裡的 feature），會原樣保留
        evidence=[
            {"type": "model_feature", "id": "mock:oa_damper_command_pct", "feature": "oa_damper_command_pct"},
        ],
        needs_human_review=False,
        model_version="mock-v0",
    )
