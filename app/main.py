"""
共用骨架的進入點。
五個模組的路由都會掛在這個 app 上。
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.common import db  # 會順便讀 .env 的設定，所以要在 install_demo_login 之前載入
from app.common import assets
from app.common import llm
from app.common.auth import install_demo_login
from app.common.auth import router as demo_login_router
from app.common.cases import router as case_router
from app.common.errors import register_error_handlers
from app.common.schemas import SuccessEnvelope
from app.modules.evidence_ocr import improved as evidence_ocr_improved
from app.modules.evidence_ocr import paddle_engine
from app.modules.evidence_ocr.pages import pages as evidence_ocr_pages
from app.modules.evidence_ocr.router import router as evidence_ocr_router
from app.modules.fault_analysis.pages import pages as fault_analysis_pages
from app.modules.fault_analysis.router import router as fault_analysis_router
from app.modules.intake.pages import pages as intake_pages
from app.modules.intake.router import router as intake_router
from app.modules.knowledge.pages import pages as knowledge_pages
from app.modules.knowledge.router import router as knowledge_router
from app.modules.work_order.pages import pages as work_order_pages
from app.modules.work_order.router import router as work_order_router
from app.web import install_web
from app.web.pages import pages as integration_pages



@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    伺服器啟動時要先做的事。
    M2 用 PaddleOCR（預設，組長 2026-10-17 定案；RTU_OCR_ENGINE=tesseract 才不用）時，先把兩個讀字器暖機（載入模型、各讀一次），使用者的第一張照片才不用等模型載入；
    結果印在終端機，健康檢查（/api/v1/health 的 ocr）也看得到。Tesseract 模式不用暖機。
    """
    if evidence_ocr_improved.ocr_engine_choice() == "paddle":
        print("M2 Paddle 暖機中（載入兩個讀字器、各讀一次；電腦剛開機或剛裝好時較久）……", flush=True)
        print(f"M2 Paddle 暖機結果：{paddle_engine.warm_up()}", flush=True)
    yield


app = FastAPI(
    title="企業 AI 維運案件協作平台",
    version="0.1.0",
    lifespan=lifespan,
)


def ocr_status() -> dict:
    """M2 目前用哪個讀字引擎；Paddle 再附上啟動暖機的結果（還沒暖機是 null）。"""
    engine = evidence_ocr_improved.ocr_engine_choice()
    return {"engine": engine, "warmup": paddle_engine.warmup_status()} if engine == "paddle" else {"engine": engine}

# 所有錯誤（缺欄位、找不到網址、模組自己回的錯）都轉成 ErrorEnvelope
register_error_handlers(app)

# Demo 登入：伺服器用 session 記住「現在是誰在操作」
install_demo_login(app)

# 共用版型用的 CSS、JavaScript（/static）；頁面的共用版型在 app/web
install_web(app)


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
            "database": db.status(),  # not_configured／ok／unavailable
            "model": llm.status(),  # ok／unavailable／model_missing／digest_mismatch
            "assets": assets.status(),  # ok／missing／hash_mismatch（Golden Case 素材、M4 手冊 PDF）
            "ocr": ocr_status(),  # M2 讀字引擎 tesseract／paddle（paddle 附暖機結果）
        },
        confidence=None,
        needs_human_review=False,
        model_version="skeleton-v0",
    )


# 共用的 API：Demo 登入、整合案件視圖
app.include_router(demo_login_router)
app.include_router(case_router)

# 各模組的 API（router.py）掛在這裡。每多一個人完成，就多一行。
app.include_router(intake_router)
app.include_router(evidence_ocr_router)
app.include_router(fault_analysis_router)
app.include_router(knowledge_router)
app.include_router(work_order_router)

# 各模組的頁面（pages.py）掛在這裡，網址 /demo 開頭。上方導覽的連結在 app/web 的 NAV_LINKS。
app.include_router(intake_pages)
app.include_router(evidence_ocr_pages)
app.include_router(fault_analysis_pages)
app.include_router(knowledge_pages)
app.include_router(work_order_pages)

# 整合頁（組長負責）：一個案件從報修到結案的完整時間線，網址 /demo/cases
app.include_router(integration_pages)