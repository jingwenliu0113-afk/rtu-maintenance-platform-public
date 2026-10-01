"""
M2 設備畫面與警報碼 OCR — API 路由

寫法照 app/modules/fault_analysis/router.py 的範本。

現在回傳的是寫死的假資料（mock），目的是讓整條流程先接得起來。
上傳的圖片只讀進來看檔名、格式與大小，不存檔、不算雜湊、不跑 OCR；之後再換成真的結果。
假資料的內容取自 Golden Case 圖片 fixtures/golden_case_001/inputs/m2_panel_alarm_E23.png（golden_case.json 步驟 3）。
「證據是不是屬於這個案件」要有資料庫才查得到，接資料庫那一步再做。
"""

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field

from app.common.auth import Actor, current_actor
from app.common.errors import ApiError
from app.common.schemas import SuccessEnvelope

router = APIRouter(prefix="/api/v1", tags=["M2 設備畫面與警報碼 OCR"])

MODULE = "evidence_ocr"
MOCK_WARNING = "目前為假資料（mock），尚未接上 OCR"
MOCK_MODEL_VERSION = "mock-v0"

# 假資料用的固定編號。GET、OCR、review 只認得這個 evidence_id。
MOCK_CASE_ID = "11111111-1111-4111-8111-111111111111"
MOCK_EVIDENCE_ID = "22222222-2222-4222-8222-222222222222"
# Golden Case 圖片 m2_panel_alarm_E23.png 的 sha256（golden_case.json 的 assets）與檔案大小
MOCK_FILENAME = "m2_panel_alarm_E23.png"
MOCK_SHA256 = "aeacf8aff51f2b4dfdbce4ca8ba0dca5bfbadcfd35c4a885cc7f832a26f22cb0"
MOCK_SIZE_BYTES = 2516

# docs/02 第 4.1 節：必做格式 JPEG、PNG、WebP；單張上限 10 MB
ALLOWED_CONTENT_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024
READ_CHUNK_BYTES = 1024 * 1024

# docs/02 第 4.2 節
ReviewStatus = Literal["unreviewed", "confirmed", "corrected", "rejected"]

# 人工覆核的四種操作（docs/02 第 5.1、5.5 節：確認、修正、駁回、要求重拍）
ReviewDecision = Literal["confirm", "correct", "reject", "request_recapture"]
DECISION_TO_STATUS: dict[str, ReviewStatus] = {
    "confirm": "confirmed",
    "correct": "corrected",
    "reject": "rejected",
    "request_recapture": "rejected",
}

# docs/06 第 3 節（第 76 行）：M2 只允許 reporter（自己上傳的圖）與 supervisor；上傳、辨識、覆核都會改資料，用同一組角色
EVIDENCE_ROLES = {"reporter", "supervisor"}


class EvidenceReviewRequest(BaseModel):
    """
    人工覆核請求（docs/02 第 5.5 節）。缺了必填欄位，會自動回 400 ErrorEnvelope。

    reviewer_id 只供顯示與稽核比對；真正身分與權限取自登入的 session（docs/06 第 3 節），
    reviewer_id 跟登入的人不一樣就擋下。
    corrections 是修正後的值（例如 alarm_code、readings），decision 為 correct 時必填。
    """
    reviewer_id: str
    decision: ReviewDecision
    corrections: dict[str, Any] = Field(default_factory=dict)
    reason: str


def _ensure_case_id(case_id: str) -> None:
    """case_id 是全平台共同 UUID（docs/02 第 4.1 節）。格式不對就不可能是既有案件。"""
    try:
        UUID(case_id)
    except ValueError:
        raise ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=MODULE)


def _ensure_evidence_id(evidence_id: str) -> None:
    """還沒接資料庫，只認得假資料那一筆。"""
    if evidence_id != MOCK_EVIDENCE_ID:
        raise ApiError(404, "EVIDENCE_NOT_FOUND", "找不到這筆證據", module=MODULE)


def _ensure_evidence_role(actor: Actor, action: str) -> None:
    """會改資料的動作只限登入的報修者或主管（沒登入時 current_actor 已經回 401）。"""
    if actor.role not in EVIDENCE_ROLES:
        raise ApiError(403, "FORBIDDEN", f"只有報修者或主管可以{action}", module=MODULE)


async def _image_size(file: UploadFile) -> int:
    """一段一段讀，算出檔案大小；超過 10 MB 就停，不再往下讀。"""
    size = 0
    while chunk := await file.read(READ_CHUNK_BYTES):
        size += len(chunk)
        if size > MAX_IMAGE_BYTES:
            raise ApiError(400, "IMAGE_TOO_LARGE", "圖片超過 10 MB，請壓縮或改傳較小的圖片",
                           module=MODULE, details={"max_bytes": MAX_IMAGE_BYTES})
    return size


def _mock_ocr_data(review_status: ReviewStatus = "unreviewed") -> dict[str, Any]:
    """一筆固定的 OCR 結果，欄位照 docs/02 第 4.2、5.2 節。"""
    return {
        "evidence_id": MOCK_EVIDENCE_ID,
        "sha256": MOCK_SHA256,
        "quality_status": "readable",
        "quality_issues": [],
        "screen_region": [[22, 20], [618, 20], [618, 340], [22, 340]],
        "raw_text": "RTU CONTROL  UNIT RTU-02  ALARM E23  SAT 13.9 C  OAD 100 %  RAT 20.2 C  STATUS FAULT",
        "normalized_text": "RTU CONTROL UNIT RTU-02 ALARM E23 SAT 13.9 C OAD 100 % RAT 20.2 C STATUS FAULT",
        "alarm_code": "E23",
        "readings": [
            {"name": "SAT", "value": 13.9, "unit": "C", "confidence": 0.91, "bbox": [55, 190, 232, 211]},
            {"name": "OAD", "value": 100, "unit": "%", "confidence": 0.88, "bbox": [335, 190, 494, 211]},
            {"name": "RAT", "value": 20.2, "unit": "C", "confidence": 0.90, "bbox": [55, 230, 232, 251]},
        ],
        "field_confidence": {"alarm_code": 0.96, "SAT": 0.91, "OAD": 0.88, "RAT": 0.90},
        "review_status": review_status,
    }


def _image_evidence() -> list[dict[str, Any]]:
    """evidence 除了 type、id，可以再加自己模組的欄位（sha256），會原樣保留。"""
    return [{"type": "image", "id": MOCK_EVIDENCE_ID, "sha256": MOCK_SHA256}]


def _mock_metadata() -> dict[str, Any]:
    """原圖中繼資料（假資料）。"""
    return {
        "evidence_id": MOCK_EVIDENCE_ID,
        "case_id": MOCK_CASE_ID,
        "sha256": MOCK_SHA256,
        "filename": MOCK_FILENAME,
        "content_type": "image/png",
        "size_bytes": MOCK_SIZE_BYTES,
        "source": "internal_web",
    }


# 「建立」型的 POST 成功時回 201 Created（docs/02 第 5.1 節）
@router.post("/cases/{case_id}/evidence/images", response_model=SuccessEnvelope, status_code=201)
async def upload_evidence_image(case_id: str, file: UploadFile = File(...),
                                asset_id: str | None = Form(None),
                                actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    上傳設備畫面圖片並建立 evidence_id。目前只讀進來看格式與大小，不存檔，回傳固定假資料。
    只有登入的報修者或主管可以上傳（沒登入 401、其他角色 403）；超過 10 MB 回 400。
    """
    _ensure_evidence_role(actor, "上傳圖片")
    _ensure_case_id(case_id)
    if file.content_type not in ALLOWED_CONTENT_TYPES:
        raise ApiError(400, "UNSUPPORTED_IMAGE_TYPE", "只接受 JPEG、PNG 或 WebP 圖片", module=MODULE)
    size_bytes = await _image_size(file)
    return SuccessEnvelope(
        case_id=case_id,
        module=MODULE,
        status="success",
        data={
            "evidence_id": MOCK_EVIDENCE_ID,
            "case_id": case_id,
            "sha256": MOCK_SHA256,
            # 下面三個是真的收到的檔案資訊，用來確認上傳有進來
            "filename": file.filename,
            "content_type": file.content_type,
            "size_bytes": size_bytes,
            "source": "internal_web",
            "asset_id": asset_id,
            "uploaded_by": actor.actor_id,
            "review_status": "unreviewed",
        },
        # 還沒做 OCR，沒有信心分數
        confidence=None,
        evidence=_image_evidence(),
        needs_human_review=True,
        warnings=[MOCK_WARNING],
        model_version=MOCK_MODEL_VERSION,
    )


# OCR 是對既有證據的動作，回 200（docs/02 第 5.1 節）
@router.post("/evidence/{evidence_id}/ocr", response_model=SuccessEnvelope, status_code=200)
def run_evidence_ocr(evidence_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    品質檢查、畫面校正、OCR 與結構化解析。目前回傳固定假資料，格式照 docs/02 第 5.2 節。
    只有登入的報修者或主管可以執行（沒登入 401、其他角色 403）。
    """
    _ensure_evidence_role(actor, "執行圖片辨識")
    _ensure_evidence_id(evidence_id)
    return SuccessEnvelope(
        case_id=MOCK_CASE_ID,
        module=MODULE,
        status="success",
        data=_mock_ocr_data(),
        confidence=0.92,
        evidence=_image_evidence(),
        needs_human_review=True,
        warnings=[MOCK_WARNING, "畫面已做透視校正，請人工確認警報碼。"],
        model_version=MOCK_MODEL_VERSION,
        processing_ms=1650,
    )


@router.get("/evidence/{evidence_id}", response_model=SuccessEnvelope)
def get_evidence(evidence_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    取得原圖中繼資料、OCR 結果、信心與覆核狀態。目前只有假資料那一筆。
    要先登入（沒登入 401）；證據是不是屬於這個人能看的案件，接資料庫時再查（組長 10/1 決定）。
    """
    _ensure_evidence_id(evidence_id)
    return SuccessEnvelope(
        case_id=MOCK_CASE_ID,
        module=MODULE,
        status="success",
        data={**_mock_metadata(), **_mock_ocr_data()},
        confidence=0.92,
        evidence=_image_evidence(),
        needs_human_review=True,
        warnings=[MOCK_WARNING],
        model_version=MOCK_MODEL_VERSION,
    )


@router.patch("/evidence/{evidence_id}/review", response_model=SuccessEnvelope, status_code=200)
def review_evidence(evidence_id: str, body: EvidenceReviewRequest,
                    actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    人工確認、修正、駁回或要求重拍。model_result 保留模型原始結果，reviewed_result 是人工的判斷。
    只有登入的報修者或主管可以覆核（沒登入 401、其他角色 403），reviewer_id 要跟登入的人一樣（不一樣 403）。
    「報修者只能覆核自己上傳的圖」要等接上資料庫才能檢查。
    """
    _ensure_evidence_role(actor, "覆核圖片辨識結果")
    if body.reviewer_id != actor.actor_id:
        raise ApiError(403, "ACTOR_MISMATCH", "reviewer_id 要跟登入的帳號一樣，不能用別人的身分覆核", module=MODULE)
    _ensure_evidence_id(evidence_id)
    if body.decision == "correct" and not body.corrections:
        raise ApiError(400, "CORRECTIONS_REQUIRED", "選擇修正時，要填修正後的值", module=MODULE)

    model = _mock_ocr_data()
    model_result = {"alarm_code": model["alarm_code"], "readings": model["readings"]}
    reviewed_result = {**model_result, **body.corrections} if body.decision in ("confirm", "correct") else None
    return SuccessEnvelope(
        case_id=MOCK_CASE_ID,
        module=MODULE,
        status="success",
        data={
            "evidence_id": evidence_id,
            "decision": body.decision,
            "review_status": DECISION_TO_STATUS[body.decision],
            "quality_status": "needs_recapture" if body.decision == "request_recapture" else model["quality_status"],
            "model_result": model_result,
            "reviewed_result": reviewed_result,
            "reason": body.reason,
            "reviewer_id": actor.actor_id,
        },
        # 覆核是人的判斷，不是模型輸出，沒有信心分數
        confidence=None,
        evidence=_image_evidence(),
        needs_human_review=False,
        warnings=[MOCK_WARNING],
        model_version=MOCK_MODEL_VERSION,
    )


@router.get("/cases/{case_id}/evidence", response_model=SuccessEnvelope)
def list_case_evidence(case_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    列出案件證據，供後續模組依 evidence_id 引用。目前固定回傳假資料那一筆。
    要先登入（沒登入 401）；這個人能不能看這個案件，接資料庫時再查（組長 10/1 決定）。
    """
    _ensure_case_id(case_id)
    ocr = _mock_ocr_data()
    item = {**_mock_metadata(), "case_id": case_id, "quality_status": ocr["quality_status"],
            "alarm_code": ocr["alarm_code"], "review_status": ocr["review_status"]}
    return SuccessEnvelope(
        case_id=case_id,
        module=MODULE,
        status="success",
        data={"items": [item], "total": 1},
        confidence=None,
        evidence=_image_evidence(),
        needs_human_review=True,
        warnings=[MOCK_WARNING],
        model_version=MOCK_MODEL_VERSION,
    )
