"""
M3 RTU 故障分析 — API 路由

【這是給五個模組抄的範本】
把 tags、網址、module 名稱、data 內容換成你自己的就好。

現在回傳的是寫死的假資料（mock），目的是讓整條流程先接得起來。
之後再把 data 裡面換成真的分析結果。
"""

from fastapi import APIRouter

from app.common.schemas import SuccessEnvelope

router = APIRouter(prefix="/api/v1", tags=["M3 RTU 故障分析"])


@router.post("/cases/{case_id}/fault-analyses", response_model=SuccessEnvelope)
def create_fault_analysis(case_id: str) -> SuccessEnvelope:
    """依感測資料判斷 RTU 故障類別。目前回傳固定假資料。"""
    return SuccessEnvelope(
        case_id=case_id,
        module="rtu_fault_analysis",
        status="success",
        data={
            "fault_analysis_id": "00000000-0000-0000-0000-000000000000",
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
        evidence=[
            {"type": "model_feature", "id": "mock:oa_damper_command_pct"},
        ],
        needs_human_review=False,
        model_version="mock-v0",
    )