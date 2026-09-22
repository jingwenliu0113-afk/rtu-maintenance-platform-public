"""
共用骨架的進入點。
五個模組的路由都會掛在這個 app 上。
"""

from fastapi import FastAPI

from app.common.schemas import SuccessEnvelope
from app.modules.fault_analysis.router import router as fault_analysis_router  # ←

app = FastAPI(
    title="企業 AI 維運案件協作平台",
    version="0.1.0",
)


@app.get("/api/v1/health", response_model=SuccessEnvelope)
def health() -> SuccessEnvelope:
    """
    服務健康檢查。

    這也是給五個模組抄的範例：
    回傳一律用 SuccessEnvelope，自己的東西放在 data 裡面。
    """
    return SuccessEnvelope(
        module="common",
        status="success",
        data={
            "service": "ok",
            "database": "not_configured",
            "model": "not_configured",
        },
        confidence=None,
        needs_human_review=False,
        model_version="skeleton-v0",
    )


# 各模組的路由掛在這裡。每多一個人完成，就多一行。
app.include_router(fault_analysis_router)  # ←