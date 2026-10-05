"""
M2 設備畫面與警報碼 OCR — API 路由（docs/02 第 5.1 節的 5 個端點）

寫法照 app/modules/fault_analysis/router.py 的範本。這個檔案只負責「接請求、檢查權限、回應格式」，
真正的工作交給其他檔案：

    POST /cases/{case_id}/evidence/images   上傳 → image_files.check_image 檢查 → evidence_store.save_upload 存檔
    POST /evidence/{evidence_id}/ocr        辨識 → baseline.run_baseline（整張原圖 OCR） → evidence_store.add_ocr_result
    GET  /evidence/{evidence_id}            查詢 → evidence_store.load_record（原圖資訊＋最新一次 OCR 結果）
    GET  /cases/{case_id}/evidence          列表 → evidence_store.list_case_records
    PATCH /evidence/{evidence_id}/review    人工覆核 → 還是假資料，第 4 步做覆核頁時再接

第 3 步（baseline）：上傳真的存檔、算 SHA-256、建立 evidence_id；OCR 用整張原圖直接辨識（docs/02 第 7.1 節）。
資料先存成檔案（runtime/evidence/），第 8 步再接資料庫。

假資料（mock）那一筆還保留：evidence_id 是 22222222-…，內容取自 Golden Case 圖片
fixtures/golden_case_001/inputs/m2_panel_alarm_E23.png（golden_case.json 步驟 3），
其他模組串接、展示用的 Golden Case 還在用它，等接資料庫、放進 seed 之後再拿掉。
「證據是不是屬於這個案件、這個人看不看得到」要有資料庫才查得到，接資料庫那一步再做。
"""

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field

from app.common.auth import Actor, current_actor
from app.common.errors import ApiError
from app.common.schemas import SuccessEnvelope
from app.modules.evidence_ocr import evidence_store
from app.modules.evidence_ocr.baseline import run_baseline
from app.modules.evidence_ocr.image_files import ImageCheckError, check_image, decode_image
from app.modules.evidence_ocr.ocr_engine import OcrEngineError

router = APIRouter(prefix="/api/v1", tags=["M2 設備畫面與警報碼 OCR"])

MODULE = "evidence_ocr"
MOCK_WARNING = "目前為假資料（mock），尚未接上 OCR"
MOCK_MODEL_VERSION = "mock-v0"

# 假資料用的固定編號（Golden Case 用）。review 目前只認得這個 evidence_id，第 4 步再接真的。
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


# ---------------------------------------------------------------------------
# 共用的檢查
# ---------------------------------------------------------------------------

def _ensure_case_id(case_id: str) -> None:
    """case_id 是全平台共同 UUID（docs/02 第 4.1 節）。格式不對就不可能是既有案件。"""
    try:
        UUID(case_id)
    except ValueError:
        raise ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=MODULE)


def _ensure_evidence_role(actor: Actor, action: str) -> None:
    """會改資料的動作只限登入的報修者或主管（沒登入時 current_actor 已經回 401）。"""
    if actor.role not in EVIDENCE_ROLES:
        raise ApiError(403, "FORBIDDEN", f"只有報修者或主管可以{action}", module=MODULE)


def _evidence_not_found() -> ApiError:
    return ApiError(404, "EVIDENCE_NOT_FOUND", "找不到這筆證據", module=MODULE)


def _load_record_or_404(evidence_id: str) -> dict[str, Any]:
    """讀一筆真的上傳過的證據；找不到就回 404。"""
    record = evidence_store.load_record(evidence_id)
    if record is None:
        raise _evidence_not_found()
    return record


async def _read_upload(file: UploadFile) -> bytes:
    """
    一段一段把上傳的檔案讀進來；累計超過 10 MB 就停，不再往下讀（docs/02 第 4.1 節）。
    這樣有人傳超大檔案時，不會整個塞進記憶體。
    """
    chunks, size = [], 0
    while chunk := await file.read(READ_CHUNK_BYTES):
        size += len(chunk)
        if size > MAX_IMAGE_BYTES:
            raise ApiError(400, "IMAGE_TOO_LARGE", "圖片超過 10 MB，請壓縮或改傳較小的圖片",
                           module=MODULE, details={"max_bytes": MAX_IMAGE_BYTES})
        chunks.append(chunk)
    return b"".join(chunks)


def _image_evidence(evidence_id: str, sha256: str) -> list[dict[str, Any]]:
    """回應裡的 evidence：type、id 之外加上 sha256（模組自己的欄位，會原樣保留）。"""
    return [{"type": "image", "id": evidence_id, "sha256": sha256}]


# ---------------------------------------------------------------------------
# 真的上傳過的證據：組回應用的小工具
# ---------------------------------------------------------------------------

# 還沒跑過 OCR 時，契約第 4.2 節的辨識欄位先給空值，讓回應格式固定
EMPTY_OCR_FIELDS: dict[str, Any] = {
    "quality_status": None, "quality_issues": [], "screen_region": None, "raw_text": "",
    "normalized_text": "", "alarm_code": None, "alarm_box": None, "readings": [], "text_blocks": [],
    "field_confidence": {},
    "review_status": "unreviewed",
}


def _public_metadata(record: dict[str, Any]) -> dict[str, Any]:
    """
    原圖的中繼資料，給 API 回應用。
    不回傳電腦上的檔案路徑（file_path）和完整的 OCR 歷史，只回使用者需要看的。
    """
    return {
        "evidence_id": record["evidence_id"],
        "case_id": record["case_id"],
        "sha256": record["sha256"],
        "filename": record["filename"],
        "content_type": record["content_type"],
        "size_bytes": record["size_bytes"],
        "width": record["width"],
        "height": record["height"],
        "source": record["source"],
        "asset_id": record["asset_id"],
        "uploaded_by": record["created_by"],
        "uploaded_at": record["created_at"],
    }


def _ocr_envelope(record: dict[str, Any], ocr_result: dict[str, Any], *, include_metadata: bool) -> SuccessEnvelope:
    """
    把一次 OCR 結果包成 SuccessEnvelope。
    include_metadata=True 時（GET 查詢），data 裡再加上原圖的中繼資料。
    """
    data = {**_public_metadata(record), **ocr_result["data"]} if include_metadata else ocr_result["data"]
    return SuccessEnvelope(
        case_id=record["case_id"],
        module=MODULE,
        status="success",
        data=data,
        confidence=ocr_result["confidence"],
        evidence=_image_evidence(record["evidence_id"], record["sha256"]),
        needs_human_review=True,            # baseline 沒有品質檢查和拒答，一律要人工確認
        warnings=ocr_result["warnings"],
        model_version=ocr_result["model_version"],
        processing_ms=ocr_result["processing_ms"],
    )


# ---------------------------------------------------------------------------
# 假資料（Golden Case 用的那一筆）
# ---------------------------------------------------------------------------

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
        # 只框警報碼那個字「E23」；這裡和 text_blocks 的每個框，都是從 Golden Case 圖片的像素實際量出來的
        "alarm_box": [163, 150, 214, 171],
        "readings": [
            {"name": "SAT", "value": 13.9, "unit": "C", "confidence": 0.91, "bbox": [55, 190, 232, 211]},
            {"name": "OAD", "value": 100, "unit": "%", "confidence": 0.88, "bbox": [335, 190, 494, 211]},
            {"name": "RAT", "value": 20.2, "unit": "C", "confidence": 0.90, "bbox": [55, 230, 232, 251]},
        ],
        # 每一行文字（照閱讀順序）；位置照 Golden Case 圖片的 A 版面
        "text_blocks": [
            {"text": "RTU CONTROL", "confidence": 0.93, "bbox": [52, 48, 247, 69]},
            {"text": "UNIT RTU-02", "confidence": 0.92, "bbox": [55, 110, 250, 131]},
            {"text": "ALARM E23", "confidence": 0.96, "bbox": [55, 150, 214, 171]},
            {"text": "SAT 13.9 C", "confidence": 0.91, "bbox": [55, 190, 232, 211]},
            {"text": "OAD 100 %", "confidence": 0.88, "bbox": [335, 190, 494, 211]},
            {"text": "RAT 20.2 C", "confidence": 0.90, "bbox": [55, 230, 232, 251]},
            {"text": "STATUS FAULT", "confidence": 0.94, "bbox": [335, 230, 548, 251]},
        ],
        "field_confidence": {"alarm_code": 0.96, "SAT": 0.91, "OAD": 0.88, "RAT": 0.90},
        "review_status": review_status,
    }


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


def _mock_envelope(data: dict[str, Any], *, case_id: str = MOCK_CASE_ID, confidence: float | None = 0.92,
                   extra_warnings: tuple[str, ...] = (), processing_ms: int = 0) -> SuccessEnvelope:
    """假資料那一筆的回應外框。"""
    return SuccessEnvelope(
        case_id=case_id,
        module=MODULE,
        status="success",
        data=data,
        confidence=confidence,
        evidence=_image_evidence(MOCK_EVIDENCE_ID, MOCK_SHA256),
        needs_human_review=True,
        warnings=[MOCK_WARNING, *extra_warnings],
        model_version=MOCK_MODEL_VERSION,
        processing_ms=processing_ms,
    )


# ---------------------------------------------------------------------------
# 端點
# ---------------------------------------------------------------------------

# OCR 回應範例：寫進 OpenAPI（docs/openapi.json、/docs 頁面），讓其他組員看得到 data 裡有哪些欄位。
# 共用的 SuccessEnvelope 把 data 定義成「任意欄位」，不加範例的話，規格檔看不到 alarm_box、text_blocks 這些欄位。
# 內容用 Golden Case 那一筆（E23）；request_id、created_at 寫固定值，規格檔每次重新產生才會一樣。
OCR_RESPONSE_EXAMPLE = {
    "request_id": "00000000-0000-4000-8000-000000000001",
    "case_id": MOCK_CASE_ID,
    "module": MODULE,
    "status": "success",
    "data": _mock_ocr_data(),
    "confidence": 0.92,
    "evidence": [{"type": "image", "id": MOCK_EVIDENCE_ID, "sha256": MOCK_SHA256}],
    "needs_human_review": True,
    "warnings": ["baseline：未做品質檢查、螢幕定位與前處理，辨識結果請人工對照原圖確認。"],
    "model_version": "baseline-raw+tesseract-5.5.3+regex-v2",
    "processing_ms": 210,
    "created_at": "2026-10-05T09:12:00+08:00",
}
OCR_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"description": "辨識結果（docs/02 第 4.2 節；baseline 與改良版格式相同）",
          "content": {"application/json": {"example": OCR_RESPONSE_EXAMPLE}}},
}


# 「建立」型的 POST 成功時回 201 Created（docs/02 第 5.1 節）
@router.post("/cases/{case_id}/evidence/images", response_model=SuccessEnvelope, status_code=201)
async def upload_evidence_image(case_id: str, file: UploadFile = File(...),
                                asset_id: str | None = Form(None),
                                actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    上傳設備畫面圖片：檢查格式、存下原檔、計算 SHA-256、建立新的 evidence_id（docs/02 第 4 節）。

    檢查順序：登入的報修者或主管（沒登入 401、其他角色 403）→ case_id 格式 → 宣稱的格式 →
    大小 ≤ 10 MB → 檔案開頭真的是 JPEG／PNG／WebP → 能解碼 → 短邊至少 200 px。
    不合格回 400，錯誤代碼見 image_files.py；不合格的檔案不會被存下來。
    """
    _ensure_evidence_role(actor, "上傳圖片")
    _ensure_case_id(case_id)
    if file.content_type not in ALLOWED_CONTENT_TYPES:
        raise ApiError(400, "UNSUPPORTED_IMAGE_TYPE", "只接受 JPEG、PNG 或 WebP 圖片", module=MODULE)
    data = await _read_upload(file)
    try:
        image = check_image(data)
    except ImageCheckError as error:
        raise ApiError(400, error.code, error.message, module=MODULE, details=error.details)

    record = evidence_store.save_upload(
        case_id, data, filename=file.filename, content_type=image.content_type, extension=image.extension,
        width=image.width, height=image.height, created_by=actor.actor_id, asset_id=asset_id)
    return SuccessEnvelope(
        case_id=case_id,
        module=MODULE,
        status="success",
        data={**_public_metadata(record), "review_status": "unreviewed"},
        confidence=None,                    # 還沒做 OCR，沒有信心分數
        evidence=_image_evidence(record["evidence_id"], record["sha256"]),
        needs_human_review=True,
        warnings=[],
        model_version="none",               # 上傳沒有用到模型
    )


# OCR 是對既有證據的動作，回 200（docs/02 第 5.1 節）
@router.post("/evidence/{evidence_id}/ocr", response_model=SuccessEnvelope, status_code=200, responses=OCR_RESPONSES)
def run_evidence_ocr(evidence_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    對一張已上傳的圖片做辨識。第 3 步是 baseline：整張原圖直接 OCR，再用正規表示式抽警報碼和讀值，
    不做品質檢查、螢幕定位與前處理（docs/02 第 7.1 節），輸出格式照第 4.2 節。

    只有登入的報修者或主管可以執行（沒登入 401、其他角色 403）。
    OCR 引擎找不到或逾時回 503、retryable=true；原圖和 evidence_id 不受影響，可以直接重試（docs/02 第 10 節）。
    每次辨識的結果都會留下來，不覆蓋前一次。
    """
    _ensure_evidence_role(actor, "執行圖片辨識")
    if evidence_id == MOCK_EVIDENCE_ID:
        return _mock_envelope(_mock_ocr_data(), extra_warnings=("畫面已做透視校正，請人工確認警報碼。",),
                              processing_ms=1650)

    record = _load_record_or_404(evidence_id)
    pixels = decode_image(evidence_store.image_path(record).read_bytes())
    if pixels is None:                      # 上傳時檢查過，正常不會發生；檔案在電腦上被弄壞才會
        raise ApiError(409, "IMAGE_DECODE_FAILED", "存下來的原圖讀不出來，請重新上傳", module=MODULE)
    try:
        result = run_baseline(pixels, evidence_id=evidence_id, sha256=record["sha256"])
    except OcrEngineError as error:
        raise ApiError(503, error.code, error.message, module=MODULE, retryable=True)

    # 辨識比較久，不鎖；存結果時 add_ocr_result 會鎖住、重新讀出最新的紀錄再追加，同時辨識兩次兩筆都會留下
    try:
        ocr_result = evidence_store.add_ocr_result(
            evidence_id, model_version=result.model_version, data=result.data, confidence=result.confidence,
            processing_ms=result.processing_ms, warnings=result.warnings)
    except evidence_store.RecordBusy:
        raise ApiError(503, "EVIDENCE_BUSY", "這張照片正在被別人更新，請稍後再辨識一次", module=MODULE,
                       retryable=True) from None
    return _ocr_envelope(record, ocr_result, include_metadata=False)


@router.get("/evidence/{evidence_id}", response_model=SuccessEnvelope)
def get_evidence(evidence_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    取得原圖中繼資料、最新一次的 OCR 結果、信心與覆核狀態。還沒做過 OCR 時，辨識欄位是空值。
    要先登入（沒登入 401）；證據是不是屬於這個人能看的案件，接資料庫時再查（組長 10/1 決定）。
    """
    if evidence_id == MOCK_EVIDENCE_ID:
        return _mock_envelope({**_mock_metadata(), **_mock_ocr_data()})

    record = _load_record_or_404(evidence_id)
    latest = evidence_store.latest_ocr_result(record)
    if latest is not None:
        return _ocr_envelope(record, latest, include_metadata=True)
    return SuccessEnvelope(
        case_id=record["case_id"],
        module=MODULE,
        status="success",
        data={**_public_metadata(record), **EMPTY_OCR_FIELDS},
        confidence=None,
        evidence=_image_evidence(record["evidence_id"], record["sha256"]),
        needs_human_review=True,
        warnings=["這張圖還沒做辨識"],
        model_version="none",
    )


@router.get("/cases/{case_id}/evidence", response_model=SuccessEnvelope)
def list_case_evidence(case_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    列出案件的所有證據（依上傳時間），供後續模組依 evidence_id 引用。
    每筆附上最新一次 OCR 的品質狀態、警報碼與覆核狀態；還沒辨識的是空值。
    要先登入（沒登入 401）；這個人能不能看這個案件，接資料庫時再查（組長 10/1 決定）。
    Golden Case 的假資料案件會多列出假資料那一筆。
    """
    _ensure_case_id(case_id)
    items = []
    for record in evidence_store.list_case_records(case_id):
        latest = evidence_store.latest_ocr_result(record)
        ocr = latest["data"] if latest else EMPTY_OCR_FIELDS
        items.append({**_public_metadata(record), "quality_status": ocr["quality_status"],
                      "alarm_code": ocr["alarm_code"], "review_status": ocr["review_status"]})
    if case_id == MOCK_CASE_ID:
        mock = _mock_ocr_data()
        items.insert(0, {**_mock_metadata(), "quality_status": mock["quality_status"],
                         "alarm_code": mock["alarm_code"], "review_status": mock["review_status"]})
    return SuccessEnvelope(
        case_id=case_id,
        module=MODULE,
        status="success",
        data={"items": items, "total": len(items)},
        confidence=None,
        evidence=[item for record in items for item in _image_evidence(record["evidence_id"], record["sha256"])],
        needs_human_review=True,
        warnings=[],
        model_version="none",
    )


@router.patch("/evidence/{evidence_id}/review", response_model=SuccessEnvelope, status_code=200)
def review_evidence(evidence_id: str, body: EvidenceReviewRequest,
                    actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    人工確認、修正、駁回或要求重拍。model_result 保留模型原始結果，reviewed_result 是人工的判斷。
    只有登入的報修者或主管可以覆核（沒登入 401、其他角色 403），reviewer_id 要跟登入的人一樣（不一樣 403）。
    「報修者只能覆核自己上傳的圖」要等接上資料庫才能檢查。
    目前只認得假資料那一筆；真的上傳的證據，第 4 步做覆核頁時再接。
    """
    _ensure_evidence_role(actor, "覆核圖片辨識結果")
    if body.reviewer_id != actor.actor_id:
        raise ApiError(403, "ACTOR_MISMATCH", "reviewer_id 要跟登入的帳號一樣，不能用別人的身分覆核", module=MODULE)
    if evidence_id != MOCK_EVIDENCE_ID:
        raise _evidence_not_found()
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
        evidence=_image_evidence(MOCK_EVIDENCE_ID, MOCK_SHA256),
        needs_human_review=False,
        warnings=[MOCK_WARNING],
        model_version=MOCK_MODEL_VERSION,
    )


