"""
M3 RTU 故障分析 — API 路由

【這是給五個模組抄的範本】
把 tags、網址、module 名稱、請求格式、data 內容換成你自己的就好。

現在回傳的是寫死的假資料（mock），目的是讓整條流程先接得起來。
之後再把 data 裡面換成真的分析結果。
"""

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.common.auth import Actor, current_actor
from app.common.errors import ApiError
from app.common.schemas import SuccessEnvelope

router = APIRouter(prefix="/api/v1", tags=["M3 RTU 故障分析"])

MODULE = "rtu_fault_analysis"
MOCK_WARNING = "目前為假資料（mock），尚未接上模型"

# 假資料用的固定編號。GET 單筆、POST reviews 只認得這個 fault_analysis_id。
MOCK_CASE_ID = "11111111-1111-4111-8111-111111111111"
MOCK_FAULT_ANALYSIS_ID = "00000000-0000-0000-0000-000000000000"
MOCK_REVIEW_ID = "00000000-0000-0000-0000-000000000001"
MOCK_DATASET_ID = "lbnl-rtu-experimental-v1"
MOCK_WINDOW_ID = "exp_case_001_window_01"

# docs/03 第 3 節的四類標籤；unknown 是拒答結果（不是第五個故障類別）
FaultLabel = Literal[
    "normal",
    "oa_damper_stuck",
    "incorrect_economizer_setpoint",
    "supply_air_temperature_sensor_bias",
    "unknown",
]


class FaultAnalysisRequest(BaseModel):
    """請求格式照 docs/03 第 4.2 節。缺了必填欄位，會自動回 400 ErrorEnvelope。"""
    telemetry_dataset_id: str
    telemetry_window_id: str
    observations: list[dict[str, Any]] = Field(default_factory=list)
    source_evidence_ids: list[str] = Field(default_factory=list)


class FaultAnalysisReviewRequest(BaseModel):
    """
    人工覆核請求（docs/03 第 4.3 節）。

    actor_id 只供顯示與稽核比對；真正身分與 supervisor 權限取自登入的 session（docs/06 第 3 節），
    actor_id 跟登入的人不一樣就擋下。
    """
    review_label: FaultLabel
    review_note: str
    actor_id: str


def _ensure_case_id(case_id: str) -> None:
    """case_id 是全平台共同 UUID（docs/03 第 4.1 節）。格式不對就不可能是既有案件。"""
    try:
        UUID(case_id)
    except ValueError:
        raise ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=MODULE)


def _ensure_fault_analysis_id(fault_analysis_id: str) -> None:
    """還沒接資料庫，只認得假資料那一筆。"""
    if fault_analysis_id != MOCK_FAULT_ANALYSIS_ID:
        raise ApiError(404, "FAULT_ANALYSIS_NOT_FOUND", "找不到這筆故障分析", module=MODULE)


def _mock_analysis(case_id: str, telemetry_dataset_id: str, telemetry_window_id: str) -> SuccessEnvelope:
    """一筆固定的故障分析結果，格式照 docs/03 第 4.2 節。"""
    return SuccessEnvelope(
        case_id=case_id,
        module=MODULE,
        status="success",
        data={
            "fault_analysis_id": MOCK_FAULT_ANALYSIS_ID,
            "telemetry_dataset_id": telemetry_dataset_id,
            "telemetry_window_id": telemetry_window_id,
            "label": "oa_damper_stuck",
            "low_confidence": False,
            "data_quality": {
                "status": "pass",
                "missing_ratio": 0.01,
            },
            "class_probabilities": {
                "normal": 0.04,
                "oa_damper_stuck": 0.87,
                "incorrect_economizer_setpoint": 0.06,
                "supply_air_temperature_sensor_bias": 0.03,
            },
        },
        confidence=0.87,
        # evidence 除了 type、id，可以再加自己模組的欄位（feature 等），會原樣保留
        evidence=[
            {
                "type": "model_feature",
                "id": f"{MOCK_FAULT_ANALYSIS_ID}:oa_damper_command_pct",
                "feature": "oa_damper_command_pct",
                "direction": "supports",
                "importance": 0.31,
                "summary": "命令值變動但混合空氣溫度反應有限",
            },
            {
                "type": "model_feature",
                "id": f"{MOCK_FAULT_ANALYSIS_ID}:mixed_air_temp_c",
                "feature": "mixed_air_temp_c",
                "direction": "supports",
                "importance": 0.22,
                "summary": "混合空氣溫度貼近回風溫度，外氣比例偏低",
            },
            {
                "type": "model_feature",
                "id": f"{MOCK_FAULT_ANALYSIS_ID}:supply_air_temp_c",
                "feature": "supply_air_temp_c",
                "direction": "opposes",
                "importance": 0.08,
                "summary": "送風溫度在正常範圍，不支持感測器偏移",
            },
        ],
        needs_human_review=False,
        warnings=[MOCK_WARNING],
        model_version="mock-v0",
    )


# 「建立」型的 POST 成功時回 201 Created（docs/03、04、05 都這樣規定）
@router.post("/cases/{case_id}/fault-analyses", response_model=SuccessEnvelope, status_code=201)
def create_fault_analysis(case_id: str, body: FaultAnalysisRequest) -> SuccessEnvelope:
    """依感測資料判斷 RTU 故障類別。目前回傳固定假資料。"""
    _ensure_case_id(case_id)
    return _mock_analysis(case_id, body.telemetry_dataset_id, body.telemetry_window_id)


@router.get("/cases/{case_id}/fault-analyses/latest", response_model=SuccessEnvelope)
def get_latest_fault_analysis(case_id: str) -> SuccessEnvelope:
    """取得這個案件最新一筆故障分析。目前回傳固定假資料。"""
    _ensure_case_id(case_id)
    return _mock_analysis(case_id, MOCK_DATASET_ID, MOCK_WINDOW_ID)


@router.get("/fault-analyses/{fault_analysis_id}", response_model=SuccessEnvelope)
def get_fault_analysis(fault_analysis_id: str) -> SuccessEnvelope:
    """用 fault_analysis_id 取得單筆故障分析。目前只有假資料那一筆。"""
    _ensure_fault_analysis_id(fault_analysis_id)
    return _mock_analysis(MOCK_CASE_ID, MOCK_DATASET_ID, MOCK_WINDOW_ID)


# 覆核是對既有分析的動作，回 200（docs/06 第 5.2 節；組長在 app/common/openapi.py 的契約清單定為 200）
@router.post("/fault-analyses/{fault_analysis_id}/reviews", response_model=SuccessEnvelope, status_code=200)
def create_fault_analysis_review(fault_analysis_id: str, body: FaultAnalysisReviewRequest,
                                 actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    主管人工覆核。model_label 保留模型原判，review_label 是主管的判斷，兩者都要回傳。
    只有登入的主管可以覆核（沒登入 401、不是主管 403），請求裡的 actor_id 要跟登入的人一樣（不一樣 403）。
    """
    if actor.role != "supervisor":
        raise ApiError(403, "FORBIDDEN", "只有主管可以覆核故障分析", module=MODULE)
    if body.actor_id != actor.actor_id:
        raise ApiError(403, "ACTOR_MISMATCH", "actor_id 要跟登入的帳號一樣，不能用別人的身分覆核", module=MODULE)
    _ensure_fault_analysis_id(fault_analysis_id)
    return SuccessEnvelope(
        case_id=MOCK_CASE_ID,
        module=MODULE,
        status="success",
        data={
            "review_id": MOCK_REVIEW_ID,
            "fault_analysis_id": fault_analysis_id,
            "model_label": "oa_damper_stuck",
            "review_label": body.review_label,
            "review_note": body.review_note,
            "actor_id": actor.actor_id,
        },
        # 覆核是人的判斷，不是模型輸出，沒有信心分數
        confidence=None,
        needs_human_review=False,
        warnings=[MOCK_WARNING],
        model_version="mock-v0",
    )
