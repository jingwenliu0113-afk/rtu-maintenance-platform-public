"""
M2 設備畫面與警報碼 OCR — API 路由（docs/02 第 5.1 節的 5 個端點）

寫法照 app/modules/fault_analysis/router.py 的範本。這個檔案只負責「接請求、檢查權限、回應格式」，
真正的工作交給其他檔案：

    POST /cases/{case_id}/evidence/images   上傳 → image_files.check_image 檢查 → evidence_store.save_upload 存檔
    POST /evidence/{evidence_id}/ocr        辨識 → improved.run_improved（第 5 步改良版） → evidence_store.add_ocr_result
    GET  /evidence/{evidence_id}            查詢 → evidence_store.load_record（原圖資訊＋最新一次 OCR 結果）
    GET  /cases/{case_id}/evidence          列表 → evidence_store.list_case_records
    PATCH /evidence/{evidence_id}/review    人工覆核 → review.build_review 檢查內容 → evidence_store.add_review

第 3 步（baseline）：上傳真的存檔、算 SHA-256、建立 evidence_id；OCR 用整張原圖直接辨識（docs/02 第 7.1 節）。
第 4 步：權限照 access.py（案件權限問共用的 cases.get_case_view；上傳、辨識、覆核、查看分開），
人工覆核真的存下來（review.py）。
第 8 步：照片資料、辨識結果、覆核都存在共用資料庫（evidence_store.py、evidence_db.py；原圖還是檔案）；
寫失敗回 503 EVIDENCE_SAVE_FAILED、可以重試。
第 5 步：OCR 端點改用改良版（improved.py：品質檢查、找螢幕、轉正增強、信心門檻，docs/02 第 7.2 節）；
baseline 保留給評估比較（evaluation.py）。要換回 baseline，把 OCR_METHOD 改成 "baseline"。
第 6 步：OCR 端點可以選填 screen_region（人工框的螢幕四個角，組長 10/10）；找不到或找錯螢幕時，用人工框的範圍重新辨識。

假資料（mock）那一筆還保留：evidence_id 是 22222222-…，內容取自 Golden Case 圖片
fixtures/golden_case_001/inputs/m2_panel_alarm_E23.png（golden_case.json 步驟 3），
其他模組串接、展示用的 Golden Case 還在用它，等接資料庫、放進 seed 之後再拿掉。
假資料那一筆的案件不在資料庫裡，所以它只檢查角色，不檢查案件權限。
"""

import hashlib
import json
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, Depends, File, Form, Header, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from app.common.auth import Actor, current_actor
from app.common.errors import ApiError
from app.common.schemas import SuccessEnvelope
from app.modules.evidence_ocr import access, evidence_db, evidence_store, improved, review, screen
from app.modules.evidence_ocr.baseline import run_baseline
from app.modules.evidence_ocr.image_files import ImageCheckError, check_image, decode_image
from app.modules.evidence_ocr.ocr_engine import OcrEngineError

router = APIRouter(prefix="/api/v1", tags=["M2 設備畫面與警報碼 OCR"])

MODULE = "evidence_ocr"
MOCK_WARNING = "目前為假資料（mock），尚未接上 OCR"
MOCK_MODEL_VERSION = "mock-v0"

# OCR 端點用哪個方法："improved"（第 5 步改良版，預設）或 "baseline"（第 3 步對照組）。
# 兩個方法輸出同一種格式（組長 10/5）；測試流程、覆核的舊測試把它固定成 baseline，結果才跟原本一樣。
OCR_METHOD = "improved"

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
DECISION_TO_STATUS = review.DECISION_TO_STATUS

# 寫法照 app/modules/fault_analysis/router.py
IdempotencyKey = Annotated[str | None, Header(
    alias="Idempotency-Key", min_length=1, max_length=200,
    description="選填。重送同一個覆核時用同一個值，只會記一次；中間有別人覆核過，也只回傳原本那一筆，"
                "不會蓋掉別人後來的判斷（docs/06 第 5.1 節）。")]
UploadIdempotencyKey = Annotated[str | None, Header(
    alias="Idempotency-Key", min_length=1, max_length=200,
    description="選填。重送同一張照片時用同一個值，只會建立一筆證據；同一個值換了檔案或欄位回 409（docs/06 第 5.1 節）。")]


class EvidenceOcrRequest(BaseModel):
    """
    辨識請求（選填；不送 body 就跟原本一樣自動找螢幕）。第 6 步人工框選螢幕（docs/02 第 7.2 節第 1 點、第 10 節；組長 10/10）。

    screen_region：使用者手動框的螢幕四個角，原圖座標（依拍攝方向轉正後的照片，跟回應的 screen_region、bbox 同一個座標），
    格式 [[x, y], [x, y], [x, y], [x, y]]，從哪個角開始、什麼順序都可以，存下來一律排成左上、右上、右下、左下。
    點數或格式不對回 400 INVALID_REQUEST；超出照片、連不成四邊形、框太小回 400 INVALID_SCREEN_REGION。
    """
    # 為什麼 screen_region 先收成「任何值」（Any），格式在端點裡才檢查：FastAPI 會在進端點之前先驗證 body，
    # 格式不對直接回 400，沒權限的人也會先拿到 400、知道座標哪裡錯。組長 10/11（#80 複查）：要先檢查角色、案件與
    # 上傳者權限，再驗證座標，所以點數、數字的檢查放到權限之後（_check_screen_region）。
    # OpenAPI 上照樣寫出正確的格式（json_schema_extra）。
    model_config = ConfigDict(json_schema_extra={"examples": [{"screen_region": [[120, 80], [920, 85], [900, 620], [130, 610]]}]})

    screen_region: Any = Field(
        default=None,
        description="選填。人工框的螢幕四個角（原圖座標 [x, y]）；不給就自動找螢幕。權限檢查通過後才驗證格式。",
        json_schema_extra={"anyOf": [{"type": "array", "minItems": 4, "maxItems": 4,
                                      "items": {"type": "array", "minItems": 2, "maxItems": 2,
                                                "items": {"type": "number"}}},
                                     {"type": "null"}]})


class EvidenceReviewRequest(BaseModel):
    """
    人工覆核請求（docs/02 第 5.5 節）。缺了必填欄位，會自動回 400 ErrorEnvelope。

    reviewer_id 只供顯示與稽核比對；真正身分與權限取自登入的 session（docs/06 第 3 節），
    reviewer_id 跟登入的人不一樣就擋下。
    corrections 是修正後的值，decision 為 correct 時必填，格式：
        {"alarm_code": "E07" 或 null（畫面上沒有警報碼）, "readings": [{"name": "SAT", "value": 18.4, "unit": "C"}]}
    理由（reason）必填，不能只有空白。
    expected_version 選填：送出的人看到的版本（GET 回應 data.version）；跟現在的版本不一樣回 409 VERSION_CONFLICT，
    避免開著舊頁面的人蓋掉別人後來的判斷。
    """
    reviewer_id: str
    decision: ReviewDecision
    corrections: dict[str, Any] = Field(default_factory=dict)
    reason: str
    expected_version: int | None = Field(default=None, ge=0, description=(
        "選填。送出前看到的版本（GET /evidence/{evidence_id} 的 data.version）；"
        "中間有人重新辨識或覆核過就回 409 VERSION_CONFLICT，請重新載入再覆核。"))


# ---------------------------------------------------------------------------
# 共用的檢查
# ---------------------------------------------------------------------------

def _ensure_case_id(case_id: str) -> None:
    """case_id 是全平台共同 UUID（docs/02 第 4.1 節）。格式不對就不可能是既有案件。"""
    try:
        UUID(case_id)
    except ValueError:
        raise ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=MODULE)


def _ensure_role(actor: Actor, roles: frozenset[str], action: str) -> None:
    """假資料那一筆用：只檢查角色（它的案件不在資料庫裡，沒辦法檢查案件權限）。"""
    if actor.role not in roles:
        raise ApiError(403, "FORBIDDEN", f"這個角色不能{action}", module=MODULE)


def _save_failed(message: str) -> ApiError:
    """寫共用資料庫失敗：什麼都沒存，可以重試（docs/02 第 10 節：不丟失原圖與 evidence_id）。"""
    return ApiError(503, "EVIDENCE_SAVE_FAILED", message, module=MODULE, retryable=True)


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
    "quality_status": None, "quality_issues": [], "screen_region": None, "screen_source": None, "raw_text": "",
    "recognized_text": "", "normalized_text": "", "tesseract_text": None, "text_source": None, "text_rereads": [],
    "alarm_code": None, "alarm_box": None, "readings": [], "text_blocks": [],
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
        data=data,
        confidence=ocr_result["confidence"],
        evidence=_image_evidence(record["evidence_id"], record["sha256"]),
        # 還沒人工覆核的結果一律要人工確認（docs/02 第 5.5 節：後續模組用未覆核結果，必須收到 needs_human_review）；
        # 要重拍、非設備畫面、有欄位沒輸出時 status 是 needs_review（docs/02 第 5.3 節）。舊紀錄沒有 status，當成 success
        status=ocr_result.get("status", "success"),
        needs_human_review=True,
        warnings=ocr_result["warnings"],
        model_version=ocr_result["model_version"],
        processing_ms=ocr_result["processing_ms"],
    )


def _review_fields(record: dict[str, Any], latest: dict[str, Any] | None) -> dict[str, Any]:
    """
    GET 和列表都要附上的「人工覆核後」欄位（docs/02 第 5.5 節），後續模組才不會把模型讀錯的值當成確認過的值。
    契約第 4.2 節原有的欄位（alarm_code、readings、quality_status 等）意思不變，一律是模型的輸出；人工的值只放在新增的欄位：

        model_result          模型讀到的警報碼和讀值（永遠不變，跟 PATCH 回應的同名欄位一樣）
        reviewed_result       人工確認或修正後的警報碼和讀值（跟 PATCH 回應的同名欄位一樣）；還沒覆核、駁回、要求重拍是 null
        value_source          要用的值在哪裡："human_review"（用 reviewed_result）、"model"（還沒有人工的值）
        review_status         現在的覆核狀態（needs_human_review 也照這個）
        version               現在的版本，覆核時當 expected_version 送回來

    沒辨識過：model_result、reviewed_result、value_source 是 null。
    """
    fields: dict[str, Any] = {"version": evidence_store.record_version(record)}
    if latest is None:
        return {**fields, "model_result": None, "reviewed_result": None, "value_source": None,
                "review_status": "unreviewed"}
    current = review.current_review(record, latest)
    reviewed = current["reviewed_result"] if current else None
    return {
        **fields,
        "model_result": review.model_result(latest["data"]),
        "reviewed_result": reviewed,
        "value_source": "human_review" if reviewed is not None else "model",
        "review_status": current["review_status"] if current else "unreviewed",
    }


def _list_item(metadata: dict[str, Any], ocr_data: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    """
    列表的一筆：原圖資訊、模型讀到的品質狀態和警報碼（原有欄位，意思不變），
    加上人工確認或修正後的警報碼（reviewed_alarm_code）、value_source 和這一筆要不要人工覆核。
    """
    reviewed = fields["reviewed_result"]
    return {
        **metadata,
        "quality_status": ocr_data["quality_status"],
        "alarm_code": ocr_data["alarm_code"],
        "reviewed_alarm_code": reviewed["alarm_code"] if reviewed else None,
        "value_source": fields["value_source"],
        "review_status": fields["review_status"],
        "needs_human_review": fields["review_status"] not in ("confirmed", "corrected"),
    }


# ---------------------------------------------------------------------------
# 假資料（Golden Case 用的那一筆）
# ---------------------------------------------------------------------------

# 假資料的完整全文：跟 _mock_ocr_data 的 text_blocks 同樣的 7 行
MOCK_RECOGNIZED_TEXT = "\n".join(["RTU CONTROL", "UNIT RTU-02", "ALARM E23", "SAT 13.9 C", "OAD 100 %", "RAT 20.2 C",
                                   "STATUS FAULT"])


def _mock_ocr_data(review_status: ReviewStatus = "unreviewed") -> dict[str, Any]:
    """一筆固定的 OCR 結果，欄位照 docs/02 第 4.2、5.2 節。"""
    return {
        "evidence_id": MOCK_EVIDENCE_ID,
        "sha256": MOCK_SHA256,
        "quality_status": "readable",
        "quality_issues": [],
        "screen_region": [[22, 20], [618, 20], [618, 340], [22, 340]],
        "screen_source": "auto",        # 螢幕範圍從哪來：auto（自動找）、manual（人工框選，第 6 步）；baseline 是 null
        # 文字欄位（docs/02 第 4.2 節）：假資料不是真的辨識，沒跑 Tesseract、沒有重辨識，
        # 來源寫 mock-v0；完整全文就是下面 text_blocks 每一行用換行接起來
        "raw_text": MOCK_RECOGNIZED_TEXT,
        "recognized_text": MOCK_RECOGNIZED_TEXT,
        "normalized_text": "RTU CONTROL UNIT RTU-02 ALARM E23 SAT 13.9 C OAD 100 % RAT 20.2 C STATUS FAULT",
        "tesseract_text": None,
        "text_source": {"engine": MOCK_MODEL_VERSION, "engine_mode": None, "preprocess": None, "reread": None,
                        "composer": None},
        "text_rereads": [],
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


def _mock_review_fields() -> dict[str, Any]:
    """假資料那一筆的覆核欄位（格式跟真的證據一樣）：覆核不存檔，所以永遠是「還沒覆核、版本 1」。"""
    data = _mock_ocr_data()
    return {"version": 1, "model_result": review.model_result(data), "reviewed_result": None,
            "value_source": "model", "review_status": "unreviewed"}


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
# 範例資料是固定的假資料，所以 model_version 和 warnings 照假資料那一筆寫（mock-v0），
# 不能標成真實辨識的版本（組長 10/10，PR #63 第 1c 點）。真實 OCR 的 model_version 由
# improved.build_model_version() 依實際的引擎與門檻設定組成完整字串。
OCR_RESPONSE_EXAMPLE = {
    "request_id": "00000000-0000-4000-8000-000000000001",
    "case_id": MOCK_CASE_ID,
    "module": MODULE,
    "status": "success",
    "data": _mock_ocr_data(),
    "confidence": 0.92,
    "evidence": [{"type": "image", "id": MOCK_EVIDENCE_ID, "sha256": MOCK_SHA256}],
    "needs_human_review": True,
    "warnings": [MOCK_WARNING],
    "model_version": MOCK_MODEL_VERSION,
    "processing_ms": 0,
    "created_at": "2026-10-05T09:12:00+08:00",
}
OCR_RESPONSES: dict[int | str, dict[str, Any]] = {
    # FastAPI 產生規格檔時會把範例裡值是 null 的欄位省略，所以在說明裡列出範例裡是 null 的欄位
    200: {"description": "辨識結果（docs/02 第 4.2 節；baseline 與改良版格式相同）。"
                         "範例是固定假資料（mock-v0）：tesseract_text 為 null（沒跑 Tesseract），"
                         "text_source 的 engine_mode、preprocess、reread、composer 為 null；"
                         "規格檔產生時 null 欄位會被省略，完整欄位見 docs/02 第 4.2 節。",
          "content": {"application/json": {"example": OCR_RESPONSE_EXAMPLE}}},
}


# 「建立」型的 POST 成功時回 201 Created（docs/02 第 5.1 節）
@router.post("/cases/{case_id}/evidence/images", response_model=SuccessEnvelope, status_code=201)
async def upload_evidence_image(case_id: str, file: UploadFile = File(...),
                                asset_id: str | None = Form(None),
                                idempotency_key: UploadIdempotencyKey = None,
                                actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    上傳設備畫面圖片：檢查格式、存下原檔、計算 SHA-256、建立新的 evidence_id（docs/02 第 4 節）。

    檢查順序：登入（沒登入 401）→ 角色（報修者、主管、技師，其他 403）→ case_id 格式 →
    案件存在而且這個人能存取（共用的案件權限：報修者只能傳自己報修的案件、技師只能傳指派給自己的案件；
    看不到一律 404）→ 案件還沒結束（已結案、已拒絕回 409）→ 宣稱的格式 → 大小 ≤ 10 MB →
    檔案開頭真的是 JPEG／PNG／WebP → 能解碼 → 短邊至少 200 px。
    不合格回 400，錯誤代碼見 image_files.py；不合格的檔案不會被存下來。

    技師上傳的是完工照片：只存檔，不需要辨識和覆核，給 M5 的完工附件引用。
    同一個案件已經有一模一樣的照片（SHA-256 相同）時，照樣存成新的一筆，並在 warnings 提醒（docs/02 第 10 節）。
    asset_id 只當關聯資料，辨識時完全不會用到。
    重送：同一個人用同一個 Idempotency-Key、同樣的檔案和欄位重送，回傳原本那一筆（不多存原圖、不多寫稽核紀錄）；
    同一個 key 換了內容回 409 IDEMPOTENCY_KEY_REUSED。
    寫共用資料庫失敗回 503 EVIDENCE_SAVE_FAILED（什麼都沒存，可以重試）。
    """
    if actor.role not in access.UPLOAD_ROLES:      # 先看角色，不合的角色連案件都不用查
        raise ApiError(403, "FORBIDDEN", "這個角色不能上傳照片", module=MODULE)
    _ensure_case_id(case_id)
    access.check_upload(case_id, actor)
    if file.content_type not in ALLOWED_CONTENT_TYPES:
        raise ApiError(400, "UNSUPPORTED_IMAGE_TYPE", "只接受 JPEG、PNG 或 WebP 圖片", module=MODULE)
    data = await _read_upload(file)
    try:
        image = check_image(data)
    except ImageCheckError as error:
        raise ApiError(400, error.code, error.message, module=MODULE, details=error.details)

    sha256 = hashlib.sha256(data).hexdigest()
    idempotency = None
    if idempotency_key is not None:
        fingerprint = hashlib.sha256(json.dumps(
            {"case_id": case_id, "sha256": sha256, "filename": file.filename, "content_type": image.content_type,
             "asset_id": asset_id}, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        try:
            earlier_id = evidence_db.find_upload_repeat(actor, idempotency_key, fingerprint)
        except evidence_db.SaveFailed:
            raise _save_failed("暫時無法確認這張照片有沒有上傳過，請再上傳一次") from None
        earlier = evidence_store.load_record(earlier_id) if earlier_id else None
        if earlier is not None:
            return _upload_envelope(earlier, [])
        idempotency = (idempotency_key, fingerprint)

    # 存檔前先找同一個案件裡一模一樣的照片（存檔後再找，就會找到自己）
    same_image = evidence_store.find_same_image(case_id, sha256)
    try:
        record = evidence_store.save_upload(
            case_id, data, filename=file.filename, content_type=image.content_type, extension=image.extension,
            width=image.width, height=image.height, actor=actor, asset_id=asset_id,
            photo_kind=access.photo_kind_for(actor), idempotency=idempotency)
    except evidence_db.SaveFailed:
        raise _save_failed("照片沒有存進去，請再上傳一次") from None
    warnings = [f"這張照片已經上傳過（證據編號 {earlier['evidence_id']}）；如果不是要重新上傳，可以繼續使用原本那一筆"
                for earlier in same_image[:1]]
    return _upload_envelope(record, warnings)


def _upload_envelope(record: dict[str, Any], warnings: list[str]) -> SuccessEnvelope:
    """上傳的回應（新上傳和重送都一樣）。"""
    return SuccessEnvelope(
        case_id=record["case_id"],
        module=MODULE,
        status="success",
        data={**_public_metadata(record), "review_status": "unreviewed"},
        confidence=None,                    # 還沒做 OCR，沒有信心分數
        evidence=_image_evidence(record["evidence_id"], record["sha256"]),
        needs_human_review=True,
        warnings=warnings,
        model_version="none",               # 上傳沒有用到模型
    )


# OCR 是對既有證據的動作，回 200（docs/02 第 5.1 節）
@router.post("/evidence/{evidence_id}/ocr", response_model=SuccessEnvelope, status_code=200, responses=OCR_RESPONSES)
def run_evidence_ocr(evidence_id: str, body: EvidenceOcrRequest | None = Body(default=None),
                     actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    對一張已上傳的圖片做辨識，輸出格式照 docs/02 第 4.2 節。用的是改良版（docs/02 第 7.2 節）：
    先檢查品質（模糊、過曝、反光、傾斜、裁切、非設備畫面），再找出螢幕、轉正、增強對比後 OCR，
    最後用驗證組選出的信心門檻決定要不要輸出警報碼和讀值。
    照片不能用時 status=needs_review、quality_status=needs_recapture 或 unrelated、alarm_code=null、readings=[]，
    warnings 有具體的重拍建議（docs/02 第 5.3 節）；信心不夠或代碼讀不懂時 alarm_code=null、status=needs_review，
    不會用規則猜一個代碼。

    權限：主管可以辨識能存取的案件裡的照片；報修者只能辨識自己上傳的照片；其他角色 403；
    看不到的案件一律 404。
    OCR 引擎找不到或逾時回 503、retryable=true；原圖和 evidence_id 不受影響，可以直接重試（docs/02 第 10 節）。
    每次辨識的結果都會留下來，不覆蓋前一次；重新辨識之後，新的結果要重新覆核。
    案件已結案或已拒絕回 409 CASE_CLOSED（不能再重新辨識）。

    人工框選螢幕（第 6 步，組長 10/10）：body 帶 screen_region（螢幕四個角）時不自動找螢幕，改用這個範圍；
    品質檢查、轉正、OCR、信心門檻照常做（框了還是模糊，照樣回 needs_recapture）。回應 data.screen_source 是
    "manual"（自動找是 "auto"，baseline 是 null），model_version 裡寫 screen-manual。
    檢查順序：權限（跟辨識一樣，沒權限的人不會知道座標對不對）→ 座標（點數格式 400 INVALID_REQUEST；
    超出照片、連不成四邊形、框太小 400 INVALID_SCREEN_REGION，details 有 reason、照片寬高）。被擋下的請求不留紀錄。
    Golden Case 假資料、baseline 不能框選（400 SCREEN_REGION_NOT_SUPPORTED）。
    """
    region_points = body.screen_region if body is not None else None
    if evidence_id == MOCK_EVIDENCE_ID:
        _ensure_role(actor, access.OCR_ROLES, "執行照片辨識")
        if region_points is not None:       # 假資料是固定的結果，不能讓它看起來像真的用人工框重新辨識過
            raise ApiError(400, "SCREEN_REGION_NOT_SUPPORTED", "Golden Case 假資料不能手動框選螢幕", module=MODULE)
        return _mock_envelope(_mock_ocr_data(), extra_warnings=("畫面已做透視校正，請人工確認警報碼。",),
                              processing_ms=1650)

    record = _load_record_or_404(evidence_id)
    access.check_ocr(record, actor)
    pixels = decode_image(evidence_store.image_path(record).read_bytes())
    if pixels is None:                      # 上傳時檢查過，正常不會發生；檔案在電腦上被弄壞才會
        raise ApiError(409, "IMAGE_DECODE_FAILED", "存下來的原圖讀不出來，請重新上傳", module=MODULE)
    manual_quad = _check_screen_region(region_points, pixels) if region_points is not None else None
    try:
        if OCR_METHOD == "baseline":
            result = run_baseline(pixels, evidence_id=evidence_id, sha256=record["sha256"])
            status, details = "success", {}
        else:
            result = improved.run_improved(pixels, evidence_id=evidence_id, sha256=record["sha256"],
                                           screen_region=manual_quad)
            status, details = result.status, result.details
            if manual_quad is not None:     # 追溯用：誰框的、原本點的座標（只存在紀錄裡，不放進 API 回應）
                details["manual_region"] = {"requested_by": actor.actor_id, "points": region_points}
    except OcrEngineError as error:
        raise ApiError(503, error.code, error.message, module=MODULE, retryable=True)

    # 辨識比較久，不鎖；存結果時 add_ocr_result 會鎖住、重新讀出最新的紀錄再追加，同時辨識兩次兩筆都會留下
    try:
        ocr_result = evidence_store.add_ocr_result(
            evidence_id, actor=actor, model_version=result.model_version, data=result.data,
            confidence=result.confidence, processing_ms=result.processing_ms, warnings=result.warnings,
            status=status, details=details)
    except evidence_store.RecordBusy:
        raise ApiError(503, "EVIDENCE_BUSY", "這張照片正在被別人更新，請稍後再辨識一次", module=MODULE,
                       retryable=True) from None
    except evidence_db.SaveFailed:
        raise _save_failed("辨識結果沒有存進去，請再辨識一次（照片沒有受影響）") from None
    return _ocr_envelope(record, ocr_result, include_metadata=False)


def _check_screen_region(points: list[list[float]], pixels: Any) -> Any:
    """
    人工框的螢幕四個角：檢查後回傳排好順序的四邊形（screen.check_manual_region）。不合格回 400。
    baseline 不找螢幕，框了也用不到，直接擋下，不要讓人以為框選有作用。
    """
    if OCR_METHOD == "baseline":
        raise ApiError(400, "SCREEN_REGION_NOT_SUPPORTED", "目前的辨識方法（baseline）不找螢幕，不能手動框選", module=MODULE)
    height, width = pixels.shape[:2]
    try:
        return screen.check_manual_region(points, width, height)
    except screen.ManualRegionError as error:
        if error.reason == "bad_shape":         # 點數不對、不是數字：跟共用的格式錯誤一樣回 INVALID_REQUEST
            raise ApiError(400, "INVALID_REQUEST", error.message, module=MODULE,
                           details={"fields": [{"field": "body.screen_region", "problem": "bad_shape"}]}) from None
        raise ApiError(400, "INVALID_SCREEN_REGION", error.message, module=MODULE,
                       details={"reason": error.reason, "width": width, "height": height}) from None


@router.get("/evidence/{evidence_id}", response_model=SuccessEnvelope)
def get_evidence(evidence_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    取得原圖中繼資料、最新一次的 OCR 結果、信心與覆核狀態。還沒做過 OCR 時，辨識欄位是空值。

    review_status 是「最新一次辨識結果」現在的覆核狀態；模型讀到的值不會因為人工修正而改變（docs/02 第 5.5 節）。
    alarm_code、readings 等辨識欄位照契約第 4.2 節，一律是模型的輸出；另外附上 model_result（模型讀到的）、
    reviewed_result（人工確認或修正後的，沒有就是 null）、value_source（"human_review" 表示要用 reviewed_result）。
    version 是現在的版本，覆核時當 expected_version 送回來。
    還沒經過人工確認或修正時，needs_human_review 一律是 true（docs/02 第 5.5 節：後續模組要收到警示）。
    權限：報修者、主管、技師、稽核，而且要能存取這張照片的案件（看不到一律 404）；Demo 管理 403。
    """
    if evidence_id == MOCK_EVIDENCE_ID:
        _ensure_role(actor, access.READ_ROLES, "查看照片")
        return _mock_envelope({**_mock_metadata(), **_mock_ocr_data(), **_mock_review_fields()})

    record = _load_record_or_404(evidence_id)
    access.check_read(record, actor)
    latest = evidence_store.latest_ocr_result(record)
    fields = _review_fields(record, latest)
    if latest is not None:
        envelope = _ocr_envelope(record, latest, include_metadata=True)
        envelope.data.update(fields)
        envelope.needs_human_review = fields["review_status"] not in ("confirmed", "corrected")
        return envelope
    return SuccessEnvelope(
        case_id=record["case_id"],
        module=MODULE,
        status="success",
        data={**_public_metadata(record), **EMPTY_OCR_FIELDS, **fields},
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
    每筆附上最新一次 OCR 的品質狀態、警報碼與現在的覆核狀態；還沒辨識的是空值。
    alarm_code 是模型讀到的，reviewed_alarm_code 是人工確認或修正後的（沒有就是 null），value_source 說明要用哪一個；
    needs_human_review 是這一筆還要不要人工覆核（confirmed、corrected 以外都要）。
    權限：報修者、主管、技師、稽核，而且要能存取這個案件（看不到一律 404）；Demo 管理 403。
    Golden Case 的假資料案件會多列出假資料那一筆。
    """
    _ensure_role(actor, access.READ_ROLES, "查看照片")
    _ensure_case_id(case_id)
    records = evidence_store.list_case_records(case_id)
    if case_id != MOCK_CASE_ID:
        access.lookup_case(case_id, actor)
    else:
        # 假資料的案件不在資料庫裡：假資料那一筆照常列出（Golden Case 用），
        # 但真的上傳到這個案件的照片，還是要通過案件權限才列出來，不能因為是假資料案件就讓所有人看到
        try:
            access.lookup_case(case_id, actor)
        except ApiError:
            records = []
    items = []
    for record in records:
        latest = evidence_store.latest_ocr_result(record)
        items.append(_list_item(_public_metadata(record), latest["data"] if latest else EMPTY_OCR_FIELDS,
                                _review_fields(record, latest)))
    if case_id == MOCK_CASE_ID:
        items.insert(0, _list_item(_mock_metadata(), _mock_ocr_data(), _mock_review_fields()))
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
def review_evidence(evidence_id: str, body: EvidenceReviewRequest, idempotency_key: IdempotencyKey = None,
                    actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    人工確認、修正、駁回或要求重拍（docs/02 第 5.5 節）。覆核的是這張照片「最新一次的辨識結果」。

    model_result 是模型原始結果（不會被改動），reviewed_result 是人工判斷後的值（駁回、要求重拍時是 null）。
    修正以目前的有效值為基底：沒填的欄位沿用上一次確認或修正後的值，不會被還原成模型的值。
    權限：主管要能存取這張照片的案件；報修者要同時符合「目前仍能存取該案件」和「照片是自己上傳的」
    （不是自己上傳的回 403 NOT_UPLOADER）；其他角色 403。reviewer_id 要跟登入的人一樣（不一樣 403）。
    案件已結案或已拒絕回 409 CASE_CLOSED（照片和紀錄照樣看得到，只是不能再改）。
    還沒辨識過回 409 OCR_NOT_RUN。理由必填（空白回 400 REASON_REQUIRED）；修正值格式不對回 400 INVALID_CORRECTIONS；
    選了修正但值跟目前的值一樣回 400 CORRECTIONS_UNCHANGED。
    有帶 expected_version 而且跟現在的版本不一樣，回 409 VERSION_CONFLICT（有人先重新辨識或覆核過了）。
    重送：同一個人用同一個 Idempotency-Key 重送，回傳原本那一筆（中間有別人覆核過也一樣，不會蓋掉）；
    同一個 key 換了內容回 409 IDEMPOTENCY_KEY_REUSED。沒帶 key 時，跟最新一筆一模一樣才算重送。
    從讀取到存檔整段鎖住這筆證據：兩個人同時覆核，兩筆都會留下（或其中一個因為版本不符被擋下）。
    """
    _ensure_role(actor, access.REVIEW_ROLES, "覆核照片辨識結果")
    if body.reviewer_id != actor.actor_id:
        raise ApiError(403, "ACTOR_MISMATCH", "reviewer_id 要跟登入的帳號一樣，不能用別人的身分覆核", module=MODULE)
    if evidence_id == MOCK_EVIDENCE_ID:
        return _mock_review(body, actor)

    # 權限在上鎖之前檢查：被擋下時共用的案件權限會另開交易寫安全紀錄、鎖案件，在鎖裡做會自己等自己。
    # 鎖住之後寫入前，evidence_db 會再確認一次案件沒有結束。
    access.check_review(_load_record_or_404(evidence_id), actor)
    try:
        with evidence_store.locked(evidence_id):
            record, saved = _save_review(evidence_id, body, idempotency_key, actor)
    except evidence_store.RecordBusy:
        raise ApiError(503, "EVIDENCE_BUSY", "這張照片正在被別人更新，請稍後再送一次", module=MODULE,
                       retryable=True) from None
    except evidence_db.SaveFailed:
        raise _save_failed("覆核沒有存進去，請再送一次") from None
    return SuccessEnvelope(
        request_id=saved["request_id"],
        case_id=record["case_id"],
        module=MODULE,
        status="success",
        data={
            "evidence_id": evidence_id,
            "decision": saved["decision"],
            "review_status": saved["review_status"],
            "quality_status": saved["quality_status"],
            "model_result": saved["model_result"],
            "reviewed_result": saved["reviewed_result"],
            "reason": saved["reason"],
            "reviewer_id": saved["reviewer_id"],
            "version": saved.get("version"),
        },
        confidence=None,                    # 覆核是人的判斷，不是模型輸出，沒有信心分數
        evidence=_image_evidence(evidence_id, record["sha256"]),
        needs_human_review=saved["review_status"] not in ("confirmed", "corrected"),
        warnings=[],
        model_version=saved["model_version"],
    )


def _save_review(evidence_id: str, body: EvidenceReviewRequest, idempotency_key: str | None,
                 actor: Actor) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    覆核的「讀出 → 檢查 → 存」，要在 evidence_store.locked() 裡呼叫。回傳 (證據紀錄, 存下來或原本的那一筆覆核)。
    順序（權限已經在上鎖前檢查過）：有沒有辨識過 → 重送（有 key 看 key；沒 key 看是不是跟最新一筆一模一樣）
    → 內容檢查 → 版本 → 存。
    重送放在內容檢查和版本檢查前面：第一次已經存好、只是回應沒收到的人重送，
    目前的值和版本都已經被第一次改掉了，要先認出是同一個請求、回原本那一筆，而不是 400 或 409。
    """
    record = _load_record_or_404(evidence_id)
    latest = evidence_store.latest_ocr_result(record)
    if latest is None:
        raise ApiError(409, "OCR_NOT_RUN", "這張照片還沒辨識，沒有結果可以覆核；請先執行辨識", module=MODULE)

    fingerprint = None
    if idempotency_key is not None:
        fingerprint = hashlib.sha256(json.dumps(
            {"evidence_id": evidence_id, "body": body.model_dump()}, sort_keys=True, ensure_ascii=False,
        ).encode("utf-8")).hexdigest()
        repeat = review.find_by_idempotency_key(record, actor.actor_id, idempotency_key, fingerprint)
        if repeat:
            return record, repeat

    else:                                                    # 沒帶 key：跟最新一筆一模一樣才算重送
        repeat = review.find_repeat(record, ocr_result_id=latest["ocr_result_id"], decision=body.decision,
                                    corrections=review.validate_corrections(body.corrections),
                                    reason=body.reason, reviewer_id=actor.actor_id)
        if repeat:
            return record, repeat

    new_review = review.build_review(
        ocr_result=latest, decision=body.decision, corrections=body.corrections, reason=body.reason,
        reviewer_id=actor.actor_id, role=actor.role, request_id=str(uuid4()),
        previous=review.current_review(record, latest), idempotency_key=idempotency_key, fingerprint=fingerprint)

    current_version = evidence_store.record_version(record)
    if body.expected_version is not None and body.expected_version != current_version:
        raise ApiError(409, "VERSION_CONFLICT", "有人剛剛重新辨識或覆核過這張照片，請重新載入看過最新的內容再覆核",
                       module=MODULE, details={"expected_version": body.expected_version,
                                               "current_version": current_version})
    return record, evidence_store.add_review(evidence_id, new_review, actor)


def _mock_review(body: EvidenceReviewRequest, actor: Actor) -> SuccessEnvelope:
    """假資料那一筆的覆核：不存檔，照請求內容回傳結果（Golden Case 用，行為跟第 3 步一樣）。"""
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
            "evidence_id": MOCK_EVIDENCE_ID,
            "decision": body.decision,
            "review_status": DECISION_TO_STATUS[body.decision],
            "quality_status": "needs_recapture" if body.decision == "request_recapture" else model["quality_status"],
            "model_result": model_result,
            "reviewed_result": reviewed_result,
            "reason": body.reason,
            "reviewer_id": actor.actor_id,
            "version": 1,                   # 假資料不存檔，版本不會變
        },
        # 覆核是人的判斷，不是模型輸出，沒有信心分數
        confidence=None,
        evidence=_image_evidence(MOCK_EVIDENCE_ID, MOCK_SHA256),
        needs_human_review=False,
        warnings=[MOCK_WARNING],
        model_version=MOCK_MODEL_VERSION,
    )
