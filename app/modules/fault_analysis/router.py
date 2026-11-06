"""
M3 RTU 故障分析 — API 路由（docs/03 第 4 節）

流程：資料品質檢查 → 正式判斷用規則版（2026-10-07 起）＋AI（Random Forest）當第二意見 →
兩者不一致或 AI 沒把握時標「需要人工確認」（實際判斷在 service.py，REPORT 6.3）。

權限（docs/06 第 3 節；「誰在操作」一律取自登入 session，不相信 request 裡自己填的身分）：
- 建立分析：主管（會寫入資料；報修者不可修改故障分析、稽核只能看）
- 感測資料匯入、從感測資料分析：主管
- 查詢：主管、稽核
- 人工覆核：只有主管；body 的 actor_id 必須等於登入的人，只用來比對與稽核，不當授權依據
被擋下的操作（角色不對、身分不符、覆核衝突）另外留安全紀錄。
會改資料的請求接受 Idempotency-Key：同一個人用同一個 key 重送，回傳第一次的結果。
"""

import hashlib
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, Header, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from app.common.auth import Actor, current_actor
from app.common.errors import ApiError
from app.common.schemas import SuccessEnvelope
from app.modules.fault_analysis import service, store, telemetry
from app.modules.fault_analysis.domain import MODULE, FaultLabel

router = APIRouter(prefix="/api/v1", tags=["M3 RTU 故障分析"])

WRITE_ROLES = ("supervisor",)
READ_ROLES = ("supervisor", "auditor")

IdempotencyKey = Annotated[str | None, Header(
    alias="Idempotency-Key", min_length=1, max_length=200,
    description="選填。重送同一個請求時用同一個值，只會建立一次（docs/06 第 5.1 節）。")]


class FaultAnalysisRequest(BaseModel):
    """
    請求格式照 docs/03 第 4.2 節。缺了必填欄位，會自動回 400 ErrorEnvelope。

    observations：每分鐘一筆、風機運轉中的 2 小時時窗（約 120 筆），欄位為 canonical 名稱，
    溫度攝氏、風門 0–100、狀態 0/1、timestamp 必須帶時區。筆數不足、單位錯誤等會回 unknown 並說明原因。
    """
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "telemetry_dataset_id": "lbnl-rtu-experimental-v1",
        "telemetry_window_id": "OA_damper_stuck_100_Spring_2021_20210406T1200",
        "observations": [{
            "timestamp": "2021-04-06T12:00:00-04:00",
            "outdoor_air_temp_c": 22.1, "return_air_temp_c": 20.3, "mixed_air_temp_c": 22.0,
            "supply_air_temp_c": 12.4, "oa_damper_command_pct": 100.0,
            "fan_status": 1, "cooling_call": 1,
        }],
        "source_evidence_ids": [],
    }]})

    telemetry_dataset_id: str
    telemetry_window_id: str
    observations: list[dict[str, Any]] = Field(default_factory=list, max_length=10_000)
    source_evidence_ids: list[str] = Field(default_factory=list)


class FaultAnalysisReviewRequest(BaseModel):
    """
    人工覆核請求（docs/03 第 4.3 節）。

    actor_id 必須等於登入的主管，只用來比對與稽核，不是授權依據（docs/06 第 3 節）。
    based_on_review_id（選填）：送出時看到的最新一筆覆核（還沒有覆核就送 null 或空字串）；
    已經有人搶先覆核時回 409，避免互相覆蓋。
    """
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "review_label": "oa_damper_stuck", "review_note": "現場確認風門致動器卡死",
        "actor_id": "supervisor_a", "based_on_review_id": None,
    }]})

    review_label: FaultLabel
    review_note: str = Field(min_length=1, max_length=2000)
    actor_id: str = Field(min_length=1, max_length=200)
    based_on_review_id: str | None = None


def _forbid(actor: Actor, case_id: str | None, attempted_action: str, message: str, **extra: Any) -> ApiError:
    store.write_security_rejection(case_id, actor, attempted_action, message, **extra)
    return ApiError(403, "FORBIDDEN", message, module=MODULE)


def _require_read(actor: Actor) -> None:
    if actor.role not in READ_ROLES:
        raise ApiError(403, "FORBIDDEN", "只有主管和稽核可以查看故障分析", module=MODULE)


def _envelope(record: dict[str, Any]) -> SuccessEnvelope:
    return service.to_envelope(record, store.audit_events(record["case_id"], record["fault_analysis_id"]))


# 「建立」型的 POST 成功時回 201 Created（docs/03、04、05 都這樣規定）
@router.post("/cases/{case_id}/fault-analyses", response_model=SuccessEnvelope, status_code=201)
def create_fault_analysis(case_id: str, body: FaultAnalysisRequest, idempotency_key: IdempotencyKey = None,
                          actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """依感測資料判斷 RTU 故障類別。正式判斷用規則版，AI 當第二意見（`data.ai_comparison`）。

    - 資料品質不足、風機沒運轉、規則版不能用，或規則版判正常／Economizer 但這段時間物理上看不出來
      → 回 `unknown`（status=needs_review）。
    - AI 第二意見信心不足、類別接近、認為看不出來，或與規則版判斷不一樣 → **不回 unknown**，照樣給規則版的判斷，
      但 `low_confidence` 與 `needs_human_review` 都是 true（status=partial），原因寫在 `warnings`，需要人工確認。
    - 整段沒有 `cooling_call`、其餘品質都合格 → 降級判斷（`method=rule_based_degraded`）：只判 R1、R3，R2 未檢查，
      沒有 AI 對照，都沒中回 `unknown`（不判正常）；一律低信心、需要人工確認。這條路沒有經過正式測試。
    """
    if actor.role not in WRITE_ROLES:
        raise _forbid(actor, case_id, store.CREATE_ACTION, "只有主管可以執行故障分析")
    if not store.case_exists(case_id):
        raise store.case_not_found()
    if not store.evidence_belongs_to_case(case_id, body.source_evidence_ids):
        # 引用的證據不在這個案件：回 404，安全紀錄只記數量，不記 ID（不留下別的案件的資訊）
        store.write_security_rejection(case_id, actor, store.CREATE_ACTION, "引用的證據不屬於這個案件",
                                       evidence_count=len(body.source_evidence_ids))
        raise store.evidence_not_found()
    request_id = str(uuid4())

    def operation(conn) -> dict[str, Any]:
        store.lock_case(conn, case_id)
        record = service.analyze(case_id=case_id, telemetry_dataset_id=body.telemetry_dataset_id,
                                 telemetry_window_id=body.telemetry_window_id, observations=body.observations,
                                 source_evidence_ids=body.source_evidence_ids)
        return _save_analysis(conn, record, actor, request_id)

    request = {"action": store.CREATE_ACTION, "case_id": case_id, "body": body.model_dump()}
    result, _ = store.run_once(actor, idempotency_key, request, operation, 201)
    return SuccessEnvelope.model_validate(result)


def _save_analysis(conn, record: dict[str, Any], actor: Actor, request_id: str, **extra: Any) -> dict[str, Any]:
    """存一筆分析、寫稽核紀錄，回傳回應內容（呼叫前要先 lock_case）。"""
    store.insert_analysis(conn, record)
    event = store.append_audit(
        conn, record["case_id"], store.CREATE_ACTION, actor, None,
        {"label": record["label"], "confidence": record["confidence"], "status": record["status"]},
        request_id, fault_analysis_id=record["fault_analysis_id"], model_version=record["model_version"],
        fallback_used=record["fallback_used"], method=record["method"], label=record["label"],
        reason=record["abstention_reason"], decision_trail=record["decision_trail"], **extra)
    return service.to_envelope(record, [event]).model_dump(mode="json")


@router.post("/cases/{case_id}/fault-analyses/from-telemetry", response_model=SuccessEnvelope, status_code=201)
def create_fault_analysis_from_telemetry(case_id: str, idempotency_key: IdempotencyKey = None,
                                         actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """主管在案件上按按鈕：依報修的設備和事發時間，從 telemetry_readings 抓事發前兩小時的資料分析。

    判斷流程跟 `POST /cases/{case_id}/fault-analyses` 完全一樣，回應多一個 `data.telemetry_source`
    （設備、時間範圍、`is_demo`）。展示資料會寫在 `warnings`。
    找不到資料（沒有報修資料、缺設備或事發時間、時間只到日期、這段時間沒有資料）時仍回 201：
    留下 `unknown` 紀錄，原因寫在 `abstention_reason`，報修流程不中斷。
    """
    if actor.role not in WRITE_ROLES:
        raise _forbid(actor, case_id, store.CREATE_ACTION, "只有主管可以執行故障分析")
    if not store.case_exists(case_id):
        raise store.case_not_found()
    request_id = str(uuid4())

    def operation(conn) -> dict[str, Any]:
        store.lock_case(conn, case_id)
        record = service.analyze_from_telemetry(case_id, telemetry.find_window(conn, case_id))
        return _save_analysis(conn, record, actor, request_id, telemetry_source=record["telemetry_source"])

    request = {"action": "fault_analysis_from_telemetry", "case_id": case_id}
    result, _ = store.run_once(actor, idempotency_key, request, operation, 201)
    return SuccessEnvelope.model_validate(result)


@router.post("/telemetry-readings/import", response_model=SuccessEnvelope, status_code=201)
def import_telemetry_readings(
        file: Annotated[UploadFile, File(description="CSV：timestamp（ISO 8601 帶時區）加 canonical 欄位，溫度攝氏、風門 0–100、狀態 0/1；"
                                                     "沒有的訊號可以留空，cooling_call、economizer_enabled 整欄可以沒有。上限 10 MB。")],
        site_code: Annotated[str, Form(min_length=1, max_length=200)],
        asset_id: Annotated[str, Form(min_length=1, max_length=200)],
        telemetry_dataset_id: Annotated[str, Form(min_length=1, max_length=200)],
        is_demo: Annotated[bool, Form(description="展示用的模擬資料填 true；一定要明確填，結果上會標示。")],
        idempotency_key: IdempotencyKey = None,
        actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """匯入一台設備的感測資料 CSV。格式不對整份不收；同設備同時間已有資料就跳過不覆蓋，回報重複幾筆。"""
    if actor.role not in WRITE_ROLES:
        raise _forbid(actor, None, store.IMPORT_ACTION, "只有主管可以匯入感測資料")
    content = file.file.read(telemetry.MAX_CSV_BYTES + 1)
    if len(content) > telemetry.MAX_CSV_BYTES:
        raise ApiError(400, "TELEMETRY_CSV_TOO_LARGE", "CSV 超過 10 MB，請分成幾個檔案匯入", module=MODULE,
                       details={"max_bytes": telemetry.MAX_CSV_BYTES})
    readings = telemetry.parse_csv(content)
    sha256 = hashlib.sha256(content).hexdigest()
    source = {"site_code": site_code, "asset_id": asset_id, "telemetry_dataset_id": telemetry_dataset_id,
              "is_demo": is_demo, "sha256": sha256}
    request_id = str(uuid4())

    def operation(conn) -> dict[str, Any]:
        if not store.asset_exists(conn, site_code, asset_id):
            raise ApiError(404, "ASSET_NOT_FOUND", "設備名冊裡沒有這台設備", module=MODULE)
        import_batch_id = str(uuid4())
        inserted = store.insert_readings(conn, readings, site_code=site_code, asset_id=asset_id,
                                         telemetry_dataset_id=telemetry_dataset_id, is_demo=is_demo,
                                         import_batch_id=import_batch_id, imported_by=actor.actor_id)
        stamps = [reading["observed_at"] for reading in readings]
        summary = {**source, "import_batch_id": import_batch_id, "row_count": len(readings), "inserted_rows": inserted,
                   "duplicate_rows": len(readings) - inserted, "first_observed_at": min(stamps).isoformat(),
                   "last_observed_at": max(stamps).isoformat()}
        store.append_audit(conn, None, store.IMPORT_ACTION, actor, None, summary, request_id)
        warnings = ([f"有 {summary['duplicate_rows']} 筆是同設備同時間的重複資料，保留原本的資料，沒有覆蓋"]
                    if summary["duplicate_rows"] else [])
        return SuccessEnvelope(case_id=None, module=MODULE, status="success", data=summary, needs_human_review=False,
                               warnings=warnings, model_version=telemetry.IMPORT_VERSION).model_dump(mode="json")

    result, _ = store.run_once(actor, idempotency_key, {"action": store.IMPORT_ACTION, **source}, operation, 201)
    return SuccessEnvelope.model_validate(result)


@router.get("/cases/{case_id}/fault-analyses/latest", response_model=SuccessEnvelope)
def get_latest_fault_analysis(case_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """取得這個案件最新一筆故障分析（含人工覆核紀錄與稽核時間軸）。"""
    _require_read(actor)
    if not store.case_exists(case_id):
        raise store.case_not_found()
    record = store.get_latest_analysis(case_id)
    if record is None:
        raise ApiError(404, "FAULT_ANALYSIS_NOT_FOUND", "這個案件還沒有故障分析", module=MODULE)
    return _envelope(record)


@router.get("/fault-analyses/{fault_analysis_id}", response_model=SuccessEnvelope)
def get_fault_analysis(fault_analysis_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """用 fault_analysis_id 取得單筆故障分析。M4、M5 用這支引用 M3 結果。"""
    _require_read(actor)
    record = store.get_analysis(fault_analysis_id)
    if record is None:
        raise store.analysis_not_found()
    return _envelope(record)


# 覆核是對既有分析的動作，不是新建資源，回 200（docs/06 第 5.2 節；組長 2026-09-30 回覆第 5 點定案，contract list 見 app/common/openapi.py）
@router.post("/fault-analyses/{fault_analysis_id}/reviews", response_model=SuccessEnvelope, status_code=200)
def create_fault_analysis_review(fault_analysis_id: str, body: FaultAnalysisReviewRequest,
                                 idempotency_key: IdempotencyKey = None,
                                 actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """主管人工覆核。model_label 保留模型原判，review_label 是主管的判斷，兩者都要回傳；覆核不會改掉原判。"""
    record = store.get_analysis(fault_analysis_id)
    if record is None:
        raise store.analysis_not_found()
    case_id = record["case_id"]
    if actor.role != "supervisor":
        raise _forbid(actor, case_id, store.REVIEW_ACTION, "只有主管可以覆核故障分析",
                      fault_analysis_id=record["fault_analysis_id"])
    if body.actor_id != actor.actor_id:
        raise _forbid(actor, case_id, store.REVIEW_ACTION, "覆核者與登入的帳號不符",
                      fault_analysis_id=record["fault_analysis_id"], claimed_actor_id=body.actor_id)
    request_id = str(uuid4())
    # 表單送空字串也當作「我看到的時候還沒有覆核」
    based_on = body.based_on_review_id or None

    def operation(conn) -> dict[str, Any]:
        store.lock_case(conn, case_id)
        latest = store.latest_review_id(conn, case_id, record["fault_analysis_id"])
        if "based_on_review_id" in body.model_fields_set and based_on != latest:
            raise ApiError(409, "REVIEW_CONFLICT", "這筆分析已有較新的覆核，請重新載入後再送出",
                           module=MODULE, details={"latest_review_id": latest})
        review_id = str(uuid4())
        event = store.append_audit(
            conn, case_id, store.REVIEW_ACTION, actor, {"model_label": record["model_label"]},
            {"review_label": body.review_label}, request_id, fault_analysis_id=record["fault_analysis_id"],
            review_id=review_id, model_label=record["model_label"], review_label=body.review_label,
            review_note=body.review_note, model_version=record["model_version"])
        review = store.reviews_from_events([event])[0]
        return SuccessEnvelope(
            case_id=case_id,
            module=MODULE,
            status="success",
            data=review,
            confidence=None,   # 覆核是人的判斷，不是模型輸出，沒有信心分數
            evidence=[{"type": "record", "id": record["fault_analysis_id"], "record_type": "fault_analysis",
                       "version": record["model_version"]}],
            needs_human_review=False,
            model_version=record["model_version"],
        ).model_dump(mode="json")

    request = {"action": store.REVIEW_ACTION, "fault_analysis_id": record["fault_analysis_id"],
               "body": body.model_dump(), "fields": sorted(body.model_fields_set)}
    try:
        result, _ = store.run_once(actor, idempotency_key, request, operation, 200)
    except ApiError as error:
        if error.code == "REVIEW_CONFLICT":
            store.write_security_rejection(case_id, actor, store.REVIEW_ACTION, error.message,
                                           fault_analysis_id=record["fault_analysis_id"])
        raise
    return SuccessEnvelope.model_validate(result)
