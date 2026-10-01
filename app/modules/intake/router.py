"""
M1 報修受理與資料補全 — API 路由

寫法照 app/modules/fault_analysis/router.py 的範本，端點照 docs/01 第 5.1 節。

現在回傳的是寫死的假資料（mock），目的是讓整條流程先接得起來：
- 不抽取欄位：不管送什麼訊息，都回 docs/01 第 5.3 節範例那一份草稿
- 不接資料庫：「案件存不存在」「是不是報修者自己的案件」要有資料庫才查得到，接資料庫那一步再做
- 不連 LINE：LINE 簽章只檢查有沒有帶，還沒用 channel secret 驗內容；去重、真的回覆 LINE 是第 5 步

LINE 真實 webhook 和本機模擬器一開始就走同一個 _handle_line_events（docs/01 第 5.1 節、docs/06 第 7 節），
之後換成真的處理時，兩邊一起換。
"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.common.auth import Actor, current_actor
from app.common.errors import ApiError
from app.common.schemas import SuccessEnvelope

router = APIRouter(prefix="/api/v1", tags=["M1 報修受理"])

MODULE = "intake"
MOCK_WARNING = "目前為假資料（mock），尚未接上規則版抽取與資料庫"
MOCK_MODEL_VERSION = "mock-v0"
SCHEMA_VERSION = "1.0"

# 假資料用的固定編號
MOCK_INTAKE_ID = "33333333-3333-4333-8333-333333333333"
MOCK_MESSAGE_ID = "msg-0001"
# 不透明的案件代碼（docs/01 第 4.1 節）：真的版本隨機產生，不能從代碼推回 case_id、地點或設備
MOCK_CASE_CODE = "K7Q2M9"
# 內部報修頁（tasks/M1 第 4 步，已跟 M5 說好）：LINE 回覆和 M5 的狀態通知都連到這裡
INTAKE_PAGE = "/demo/intake"

# docs/01 第 4.2 節
ImpactLevel = Literal["none", "low", "medium", "high", "unknown"]
# 報修草稿的處理進度（M1 自己的，不是共用的案件狀態 CaseState）
IntakeStatus = Literal["collecting", "needs_information", "submitted"]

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
    """
    schema_version: Literal["1.0"]
    message_id: str = Field(min_length=1)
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
    asset_description: str | None = None
    symptom_summary: str | None = None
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


def _internal_link(case_code: str) -> str:
    """LINE 上給的內部連結。第 8 步再在前面接上公司內部／VPN 的網址。"""
    return f"{INTAKE_PAGE}?case_code={case_code}"


def _mock_draft(reporter_id: str, message_id: str = MOCK_MESSAGE_ID) -> dict[str, Any]:
    """
    一份固定的報修草稿，內容照 docs/01 第 5.3 節，原文是第 5.2 節的範例句：
    「桃園一廠三樓的 RTU-03 從今天早上開始送風不冷，辦公區已經很悶，沒有聞到燒焦味。」
    每個有值的欄位都附原文出處（docs/01 第 5.3 節：沒有原文依據的欄位不可以填值）。
    """
    def source(quote: str) -> list[dict[str, str]]:
        return [{"message_id": message_id, "quote": quote}]

    return {
        "intake_id": MOCK_INTAKE_ID,
        "intake_status": "collecting",
        "case_code": MOCK_CASE_CODE,
        "case_state": "INTAKE_DRAFT",
        "schema_version": SCHEMA_VERSION,
        "fields": {
            "site_code": "TY-PLANT-01",
            "asset_id": "RTU-03",
            "asset_description": None,
            "symptom_summary": "RTU-03 自上午起送風不冷，辦公區悶熱。",
            "observed_at": "2026-09-21T08:00:00+08:00",
            "observed_at_unknown": False,
            "impact_level": "medium",
            "safety_concern": False,
            "evidence_ids": [],
            "reporter_id": reporter_id,
        },
        "missing_fields": [],
        "conflicts": [],
        "next_question": None,
        "field_confidence": {
            "site_code": 0.95,
            "asset_id": 0.98,
            "symptom_summary": 0.90,
            "observed_at": 0.82,
            "impact_level": 0.70,
            "safety_concern": 0.85,
        },
        "field_sources": {
            "site_code": source("桃園一廠"),
            "asset_id": source("RTU-03"),
            "symptom_summary": source("送風不冷，辦公區已經很悶"),
            "observed_at": source("今天早上"),
            "impact_level": source("辦公區已經很悶"),
            "safety_concern": source("沒有聞到燒焦味"),
        },
        # 人工修正另外記，不覆蓋原本抽到的值與出處（docs/06 第 3 節：更正只能另留人工值與 audit）
        "manual_overrides": {},
    }


def _draft_envelope(case_id: str, data: dict[str, Any], message_id: str = MOCK_MESSAGE_ID) -> SuccessEnvelope:
    return SuccessEnvelope(
        case_id=case_id,
        module=MODULE,
        # 送主管審核前一律要人看（docs/01 第 5.3 節）
        status="needs_review",
        data=data,
        confidence=0.88,
        evidence=[{"type": "message", "id": message_id}],
        needs_human_review=True,
        warnings=[MOCK_WARNING],
        model_version=MOCK_MODEL_VERSION,
    )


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
    假資料版每次都產生新的 case_id、intake_id，不存資料庫；Idempotency-Key 先收下，接資料庫後用來去重。
    """
    _ensure_role(actor, CREATE_ROLES, "建立報修案件")
    case_id = str(uuid4())
    return SuccessEnvelope(
        case_id=case_id,
        module=MODULE,
        status="success",
        data={
            "case_id": case_id,
            "intake_id": str(uuid4()),
            "case_code": MOCK_CASE_CODE,
            "case_state": "INTAKE_DRAFT",
            "intake_status": "collecting",
            "schema_version": SCHEMA_VERSION,
            "reporter_id": actor.actor_id,
            "intake_page": _internal_link(MOCK_CASE_CODE),
        },
        confidence=None,
        needs_human_review=True,
        warnings=[MOCK_WARNING],
        model_version=MOCK_MODEL_VERSION,
    )


@router.post("/cases/{case_id}/intake/messages", response_model=SuccessEnvelope)
def post_intake_message(case_id: str, body: IntakeMessageRequest,
                        actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    收一則報修訊息，抽取欄位並回傳下一個必要追問。目前不管內容，回傳固定草稿。
    只有登入的報修者可以送；reporter_id 要跟登入的人一樣（不一樣 403）。
    """
    _ensure_role(actor, CREATE_ROLES, "送出報修訊息")
    if body.reporter_id != actor.actor_id:
        raise ApiError(403, "ACTOR_MISMATCH", "reporter_id 要跟登入的帳號一樣，不能用別人的身分報修", module=MODULE)
    _ensure_case_id(case_id)
    return _draft_envelope(case_id, _mock_draft(actor.actor_id, body.message_id), body.message_id)


@router.get("/cases/{case_id}/intake", response_model=SuccessEnvelope)
def get_intake(case_id: str, actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """取得目前的報修草稿、來源原文、缺漏與警示。報修者、主管、稽核可以看。"""
    _ensure_role(actor, VIEW_ROLES, "查看報修草稿")
    _ensure_case_id(case_id)
    # 假資料版沒有資料庫，報修者固定是 reporter_a
    return _draft_envelope(case_id, _mock_draft("reporter_a"))


@router.patch("/cases/{case_id}/intake", response_model=SuccessEnvelope)
def patch_intake(case_id: str, body: IntakePatchRequest,
                 actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    儲存報修者或主管的人工修正。改過的欄位記在 manual_overrides（新值、舊值、誰改的），
    原本抽到的出處 field_sources 保留不動。假資料版不存資料庫、不寫稽核紀錄。
    """
    _ensure_role(actor, EDIT_ROLES, "修改報修草稿")
    _ensure_case_id(case_id)
    changes = body.fields.model_dump(mode="json", exclude_unset=True)
    if not changes:
        raise ApiError(400, "INTAKE_NO_CHANGES", "沒有要修改的欄位", module=MODULE)

    data = _mock_draft("reporter_a")
    for field, value in changes.items():
        data["manual_overrides"][field] = {
            "value": value,
            "previous_value": data["fields"][field],
            "actor_id": actor.actor_id,
            "role": actor.role,
        }
        data["fields"][field] = value
    return _draft_envelope(case_id, data)


@router.post("/cases/{case_id}/intake/submit", response_model=SuccessEnvelope)
def submit_intake(case_id: str, body: IntakeSubmitRequest, actor: Actor = Depends(current_actor),
                  idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> SuccessEnvelope:
    """
    驗證必要欄位，向共用狀態機提出 INTAKE_DRAFT → PENDING_ANALYSIS（docs/01 第 3 節第 5 點）。
    只有報修者本人可以送出。假資料版不驗證、不改狀態，直接回「已送出」。
    """
    _ensure_role(actor, CREATE_ROLES, "送出報修")
    _ensure_case_id(case_id)
    data = _mock_draft("reporter_a")
    data["intake_status"] = "submitted"
    data["case_state"] = "PENDING_ANALYSIS"
    return _draft_envelope(case_id, data)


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
