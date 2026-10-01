"""
M1 報修受理與資料補全 — API 路由

寫法照 app/modules/fault_analysis/router.py 的範本，端點照 docs/01 第 5.1 節。

第 2 步：報修的 5 個端點改用正式規則版（rules.py 抽取、draft.py 合併與追問），不用 AI（docs/01 第 7.1 節）。
- 資料先存在記憶體（store.py），伺服器重開就會消失；第 8 步改存共用資料庫、改用 case_state 改狀態
- 地點、設備先用程式裡的名冊（roster.py），第 8 步改讀共用的 sites、assets

LINE 兩個端點還是假資料：簽章只檢查有沒有帶，去重、真的建立案件、回覆 LINE 是第 5 步。
真實 webhook 和本機模擬器一開始就走同一個 _handle_line_events（docs/06 第 7 節），之後兩邊一起換。
"""

import time
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.common.auth import Actor, current_actor
from app.common.errors import ApiError
from app.common.schemas import SuccessEnvelope
from app.modules.intake import roster
from app.modules.intake.draft import RULE_VERSION, SCHEMA_VERSION
from app.modules.intake.store import CaseRecord, store

router = APIRouter(prefix="/api/v1", tags=["M1 報修受理"])

MODULE = "intake"
MEMORY_WARNING = "資料目前只存在記憶體，伺服器重開就會消失（第 8 步改存共用資料庫）"
MOCK_WARNING = "LINE 目前為假資料（mock），尚未驗證簽章、去重或真的建立案件"
MOCK_MODEL_VERSION = "mock-v0"

# LINE 假資料用的案件代碼；第 5 步改成真的建立案件
MOCK_CASE_CODE = "K7Q2M9"
# 內部報修頁（tasks/M1 第 4 步，已跟 M5 說好）：LINE 回覆和 M5 的狀態通知都連到這裡
INTAKE_PAGE = "/demo/intake"

# docs/01 第 4.2 節
ImpactLevel = Literal["none", "low", "medium", "high", "unknown"]

# docs/06 第 3 節：建立案件、送訊息、送出分析只限報修者本人；更正草稿報修者和主管都可以；稽核唯讀
CREATE_ROLES = {"reporter"}
EDIT_ROLES = {"reporter", "supervisor"}
VIEW_ROLES = {"reporter", "supervisor", "auditor"}
ROLE_NAMES = {"reporter": "報修者", "supervisor": "主管", "auditor": "稽核"}

# LINE 只認得這兩個命令（docs/01 第 3 節第 7 點）；其他內容一律回說明，不收故障描述
LINE_START = "開始報修"
LINE_STATUS = "查詢"


class IntakeMessageRequest(BaseModel):
    """
    內部報修頁送來的一則訊息（docs/01 第 5.2 節）。缺了必填欄位，會自動回 400 ErrorEnvelope。

    reporter_id 只供比對；真正身分取自登入的 session（docs/06 第 3 節），跟登入的人不一樣就擋下。
    channel 只有 internal_web：LINE 不收故障描述（docs/01 第 3 節第 8 點），不會從 LINE 送到這裡。
    sent_at 要帶時區：「昨天」「今天早上」靠它換算。
    """
    schema_version: Literal["1.0"]
    message_id: str = Field(min_length=1, max_length=100)
    reporter_id: str
    text: str = Field(min_length=1, max_length=2000)
    sent_at: datetime
    channel: Literal["internal_web"]


class IntakeFieldsPatch(BaseModel):
    """
    人工修正的欄位（docs/01 第 4.2 節）。只送要改的欄位；沒送的不動。

    reporter_id 不能改（來自登入身分），evidence_ids 由 M2 建立，所以都不在這裡。
    多送了契約沒有的欄位會回 400，不會悄悄忽略。
    """
    model_config = ConfigDict(extra="forbid")

    site_code: str | None = None
    asset_id: str | None = None
    asset_description: str | None = Field(default=None, max_length=200)
    symptom_summary: str | None = Field(default=None, max_length=300)
    observed_at: datetime | None = None
    observed_at_unknown: bool | None = None
    impact_level: ImpactLevel | None = None
    safety_concern: bool | None = None


class IntakePatchRequest(BaseModel):
    """PATCH 的請求：要改的欄位，加上一句修改原因（寫進稽核紀錄用）。"""
    fields: IntakeFieldsPatch
    note: str | None = Field(default=None, max_length=500)


class IntakeSubmitRequest(BaseModel):
    """送出分析前，報修者必須在內部頁面確認過草稿（docs/01 第 4.3 節最後一項）。"""
    confirmed: Literal[True]


class LineSource(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: str
    userId: str | None = None


class LineMessage(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: str
    text: str | None = None


class LineEvent(BaseModel):
    """LINE Messaging API 的一個 webhook 事件，只取用得到的欄位；其他欄位原樣保留不處理。"""
    model_config = ConfigDict(extra="allow")
    type: str
    webhookEventId: str = Field(min_length=1)
    timestamp: int
    source: LineSource | None = None
    replyToken: str | None = None
    message: LineMessage | None = None


class LineWebhookBody(BaseModel):
    """
    LINE webhook 的內容。真實 LINE 和本機模擬器都送這個格式，
    模擬器才能跟真的走同一套處理（docs/06 第 7 節：不得維護兩套業務邏輯）。
    """
    destination: str | None = None
    events: list[LineEvent]


def _ensure_case_id(case_id: str) -> None:
    """case_id 是全平台共同 UUID（docs/01 第 4.1 節）。格式不對就不可能是既有案件。"""
    try:
        UUID(case_id)
    except ValueError:
        raise ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=MODULE)


def _ensure_role(actor: Actor, roles: set[str], action: str) -> None:
    """沒登入時 current_actor 已經回 401；登入了但角色不對回 403。"""
    if actor.role not in roles:
        allowed = "或".join(name for role, name in ROLE_NAMES.items() if role in roles)
        raise ApiError(403, "FORBIDDEN", f"只有{allowed}可以{action}", module=MODULE)


def _record(case_id: str, actor: Actor) -> CaseRecord:
    """
    找案件。報修者只看得到自己的案件（docs/06 第 3 節）：別人的案件一樣回 404，
    不讓人從錯誤訊息猜出某個 case_id 存不存在。
    """
    _ensure_case_id(case_id)
    record = store.get(case_id)
    if record is None or (actor.role == "reporter" and record.reporter_id != actor.actor_id):
        raise ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module=MODULE)
    return record


def _ensure_editable(record: CaseRecord) -> None:
    if record.case_state != "INTAKE_DRAFT":
        raise ApiError(409, "INTAKE_NOT_EDITABLE", "這個案件已經送出，不能再修改報修內容",
                       module=MODULE, details={"case_state": record.case_state})


def _internal_link(case_code: str) -> str:
    """LINE 上給的內部連結。第 8 步再在前面接上公司內部／VPN 的網址。"""
    return f"{INTAKE_PAGE}?case_code={case_code}"


def _warnings(record: CaseRecord) -> list[str]:
    draft = record.draft
    warnings = [MEMORY_WARNING]
    if draft.security_flags:
        warnings.append("訊息裡有要求改變規則或取得內部資料的內容，已忽略該句並記錄")
    warnings += [f"{item['value']} 不在設備名冊，沒有填入" for item in draft.rejected_values]
    warnings += draft.notices
    return warnings


def _draft_envelope(record: CaseRecord, started: float) -> SuccessEnvelope:
    draft = record.draft
    return SuccessEnvelope(
        case_id=record.case_id,
        module=MODULE,
        # 送主管審核前一律要人看（docs/01 第 5.3 節）
        status="needs_review",
        data=draft.to_data(record.intake_id, record.case_code, record.case_state),
        confidence=draft.confidence(),
        evidence=[{"type": "message", "id": message_id} for message_id in draft.message_ids],
        needs_human_review=True,
        warnings=_warnings(record),
        model_version=RULE_VERSION,
        processing_ms=int((time.perf_counter() - started) * 1000),
    )


def _validate_manual(changes: dict[str, Any], record: CaseRecord) -> None:
    """人工修正也要過名冊檢查（docs/01 第 7.2 節第 3 點）：名冊裡沒有的地點、設備一律拒絕。"""
    current = record.draft.output_fields()
    site_code = changes.get("site_code", current["site_code"])
    if "site_code" in changes and changes["site_code"] is not None and not roster.is_valid_site(site_code):
        raise ApiError(400, "SITE_NOT_FOUND", "地點不在名冊裡", module=MODULE, details={"field": "site_code"})
    asset_id = changes.get("asset_id", current["asset_id"])
    if asset_id is not None and ("asset_id" in changes or "site_code" in changes) \
            and not roster.is_valid_asset(asset_id, site_code):
        raise ApiError(400, "ASSET_NOT_FOUND", "設備不在這個地點的名冊裡", module=MODULE,
                       details={"field": "asset_id"})


def _line_reply(event: LineEvent) -> list[dict[str, str]]:
    """
    依 LINE 訊息決定回覆。回覆只能用白名單模板（docs/01 第 5.5 節）：
    開始報修、案件代碼、概略狀態、內部連結、一般說明。不回設備細節或故障描述。
    """
    text = (event.message.text or "").strip() if event.message and event.message.type == "text" else ""
    if text == LINE_START:
        reply = (f"已建立報修，案件代碼 {MOCK_CASE_CODE}。\n"
                 f"請在公司內部網路打開下面的連結，填寫是哪一台設備、發生什麼狀況：\n"
                 f"{_internal_link(MOCK_CASE_CODE)}")
    elif text.startswith(LINE_STATUS):
        reply = f"案件 {MOCK_CASE_CODE} 目前狀態：報修資料整理中。\n詳細內容請看：{_internal_link(MOCK_CASE_CODE)}"
    else:
        reply = (f"這個帳號只能「{LINE_START}」或「{LINE_STATUS} 案件代碼」。\n"
                 "設備和故障的細節請到公司內部報修頁填寫，不要在 LINE 上傳送。")
    return [{"type": "text", "text": reply}]


def _handle_line_events(body: LineWebhookBody, channel: Literal["line", "line_simulator"]) -> SuccessEnvelope:
    """
    真實 LINE 和本機模擬器共用的處理。

    回應裡不放 LINE 使用者識別值（docs/01 第 5.5 節）。假資料版還不去重，duplicate 一律是 false。
    """
    results = [
        {"event_id": event.webhookEventId, "duplicate": False, "replies": _line_reply(event)}
        for event in body.events
    ]
    return SuccessEnvelope(
        module=MODULE,
        status="success",
        data={"channel": channel, "received_events": len(body.events), "results": results},
        confidence=None,
        needs_human_review=False,
        warnings=[MOCK_WARNING],
        model_version=MOCK_MODEL_VERSION,
    )


# 「建立」型的 POST 成功時回 201 Created（docs/01 第 5.1 節）
@router.post("/cases", response_model=SuccessEnvelope, status_code=201)
def create_case(actor: Actor = Depends(current_actor),
                idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> SuccessEnvelope:
    """
    建立案件：產生 case_id、intake_id 與不透明的 case_code（docs/01 第 4.1 節）。
    只有登入的報修者可以建立（沒登入 401、其他角色 403）；reporter_id 取自登入身分。
    同一個人用同一個 Idempotency-Key 重送，回傳第一次建立的案件，不會開出兩個。
    """
    _ensure_role(actor, CREATE_ROLES, "建立報修案件")
    record = store.create(actor.actor_id, idempotency_key)
    return SuccessEnvelope(
        case_id=record.case_id,
        module=MODULE,
        status="success",
        data={
            "case_id": record.case_id,
            "intake_id": record.intake_id,
            "case_code": record.case_code,
            "case_state": record.case_state,
            "intake_status": record.draft.status(),
            "schema_version": SCHEMA_VERSION,
            "reporter_id": record.reporter_id,
            "intake_page": _internal_link(record.case_code),
        },
        confidence=None,
        needs_human_review=True,
        warnings=[MEMORY_WARNING],
        model_version=RULE_VERSION,
    )


@router.post("/cases/{case_id}/intake/messages", response_model=SuccessEnvelope)
def post_intake_message(case_id: str, body: IntakeMessageRequest,
                        actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    收一則報修訊息：用規則版抽取欄位、跟之前的訊息合併，回傳缺漏、矛盾與下一個追問（每次最多一題）。
    只有報修者本人可以送；reporter_id 要跟登入的人一樣（不一樣 403）。
    同一個 message_id 重送只算一次。
    """
    started = time.perf_counter()
    _ensure_role(actor, CREATE_ROLES, "送出報修訊息")
    if body.reporter_id != actor.actor_id:
        raise ApiError(403, "ACTOR_MISMATCH", "reporter_id 要跟登入的帳號一樣，不能用別人的身分報修", module=MODULE)
    if body.sent_at.tzinfo is None:
        raise ApiError(400, "INVALID_REQUEST", "sent_at 要帶時區，例如 2026-09-21T09:10:00+08:00",
                       module=MODULE, details={"fields": [{"field": "body.sent_at"}]})
    record = _record(case_id, actor)
    with store.lock:
        _ensure_editable(record)
        record.draft.apply_message(body.message_id, body.text, body.sent_at)
        return _draft_envelope(record, started)


@router.get("/cases/{case_id}/intake", response_model=SuccessEnvelope)
def get_intake(case_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """取得目前的報修草稿、來源原文、缺漏與警示。報修者（自己的案件）、主管、稽核可以看。"""
    started = time.perf_counter()
    _ensure_role(actor, VIEW_ROLES, "查看報修草稿")
    record = _record(case_id, actor)
    return _draft_envelope(record, started)


@router.patch("/cases/{case_id}/intake", response_model=SuccessEnvelope)
def patch_intake(case_id: str, body: IntakePatchRequest,
                 actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    儲存報修者或主管的人工修正。改過的欄位記在 manual_overrides（新值、舊值、誰改的），
    原本抽到的出處 field_sources 保留不動。地點、設備要在名冊裡（不在回 400）。
    稽核紀錄在第 8 步接資料庫時一起寫。
    """
    started = time.perf_counter()
    _ensure_role(actor, EDIT_ROLES, "修改報修草稿")
    record = _record(case_id, actor)
    changes = body.fields.model_dump(mode="json", exclude_unset=True)
    if not changes:
        raise ApiError(400, "INTAKE_NO_CHANGES", "沒有要修改的欄位", module=MODULE)
    with store.lock:
        _ensure_editable(record)
        _validate_manual(changes, record)
        record.draft.apply_manual(changes, actor.actor_id, actor.role)
        return _draft_envelope(record, started)


@router.post("/cases/{case_id}/intake/submit", response_model=SuccessEnvelope)
def submit_intake(case_id: str, body: IntakeSubmitRequest, actor: Actor = Depends(current_actor),
                  idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> SuccessEnvelope:
    """
    驗證必要欄位（docs/01 第 4.3 節），通過才送出分析：INTAKE_DRAFT → PENDING_ANALYSIS。
    只有報修者本人可以送出。還缺資料或有矛盾回 409，並列出原因。
    已經送出的再送一次，回傳目前的結果，不會再改一次。
    這一步狀態先改在記憶體裡；第 8 步改用 app/common/case_state.py。
    """
    started = time.perf_counter()
    _ensure_role(actor, CREATE_ROLES, "送出報修")
    record = _record(case_id, actor)
    with store.lock:
        if record.draft.submitted:
            return _draft_envelope(record, started)
        _ensure_editable(record)
        blockers = record.draft.submit_blockers()
        if blockers:
            raise ApiError(409, "INTAKE_INCOMPLETE", "報修資料還不完整，不能送出分析", module=MODULE,
                           details={"missing_fields": record.draft.missing_fields(),
                                    "conflicts": sorted(record.draft.conflicts),
                                    "submit_blockers": blockers})
        record.draft.submitted = True
        record.draft.asked = None
        record.case_state = "PENDING_ANALYSIS"
        return _draft_envelope(record, started)


@router.post("/integrations/line/webhook", response_model=SuccessEnvelope)
async def line_webhook(request: Request,
                       x_line_signature: str | None = Header(default=None, alias="X-Line-Signature")) -> SuccessEnvelope:
    """
    真實 LINE Official Account 的 webhook。LINE 平台送來的請求沒有 Demo 登入，靠簽章確認來源。
    假資料版只檢查有沒有帶簽章；用 channel secret 驗內容、用事件 ID 去重、真的回覆 LINE 是第 5 步。
    內容要讀原始的 bytes（之後驗簽章要用），所以不讓 FastAPI 先解析。
    """
    if not x_line_signature:
        raise ApiError(401, "LINE_SIGNATURE_INVALID", "LINE 簽章驗證失敗", module=MODULE)
    try:
        body = LineWebhookBody.model_validate_json(await request.body())
    except ValidationError:
        raise ApiError(400, "LINE_EVENT_INVALID", "LINE 事件格式不正確", module=MODULE)
    return _handle_line_events(body, "line")


@router.post("/integrations/line-simulator/events", response_model=SuccessEnvelope)
def line_simulator_events(body: LineWebhookBody) -> SuccessEnvelope:
    """
    本機 LINE 模擬器：送跟真實 LINE 一樣格式的事件，走同一個 _handle_line_events。
    LINE 或外網不能用時，展示改用這裡（docs/01 第 10 節）。
    """
    return _handle_line_events(body, "line_simulator")
