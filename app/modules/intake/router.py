"""
M1 報修受理與資料補全 — API 路由

寫法照 app/modules/fault_analysis/router.py 的範本，端點照 docs/01 第 5.1 節。

第 2 步：報修的 5 個端點改用正式規則版（rules.py 抽取、draft.py 合併與追問），不用 AI（docs/01 第 7.1 節）。
- 案件、草稿存共用資料庫（store.py）；改狀態一律用 app/common/case_state.py（第 8 步）
- 地點、設備在不在名冊裡：讀共用的 sites、assets（roster.from_database，第 8 步）

LINE（第 5 步）：真實 webhook 和本機模擬器都呼叫 line.py 的同一套處理（docs/06 第 7 節）。
- 真實 webhook 用 .env 的 LINE_CHANNEL_SECRET 驗簽章；沒設定就回 503，展示改用模擬器
- 用 LINE 事件 ID 去重；「開始報修」建立案件，回案件代碼和內部連結；回覆只用白名單模板
- 真實 webhook 用 replyToken 把回覆送回 LINE（line_api.py，要 .env 的 LINE_CHANNEL_ACCESS_TOKEN）；
  同一個事件重送不再回一次；沒設定 token 或 LINE 回錯誤，照樣回 200，結果寫在每個事件的 delivery
- 狀態通知（第 8 步）：M5 放進 notifications 表的通知，用 notify.py 送出（主管、Demo 管理按，或用指令跑）
"""

import base64
import hashlib
import hmac
import os
import time
from datetime import datetime
from typing import Any, Callable, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.common import audit, case_state, db
from app.common.auth import Actor, current_actor
from app.common.errors import ApiError
from app.common.schemas import SuccessEnvelope
from app.modules.intake import line, line_api, notify, roster
from app.modules.intake.draft import RULE_VERSION, SCHEMA_VERSION
from app.modules.intake.store import CaseRecord, store

router = APIRouter(prefix="/api/v1", tags=["M1 報修受理"])

MODULE = "intake"
LINE_VERSION = "line-rules-v1"
LINE_NOT_CONFIGURED_WARNING = "沒有設定 LINE_CHANNEL_ACCESS_TOKEN，回覆沒有送回 LINE（展示請用本機 LINE 模擬器）"
LINE_FAILED_WARNING = "有回覆沒有送到 LINE，原因寫在每個事件的 delivery"

# docs/01 第 4.2 節
ImpactLevel = Literal["none", "low", "medium", "high", "unknown"]

# docs/06 第 3 節：建立案件、送訊息、送出分析只限報修者本人；更正草稿報修者和主管都可以；稽核唯讀
CREATE_ROLES = {"reporter"}
EDIT_ROLES = {"reporter", "supervisor"}
VIEW_ROLES = {"reporter", "supervisor", "auditor"}
# 送出狀態通知：主管或 Demo 管理（docs/01 第 5 節 API 表）
DISPATCH_ROLES = {"supervisor", "admin"}
ROLE_NAMES = {"reporter": "報修者", "supervisor": "主管", "auditor": "稽核", "admin": "Demo 管理"}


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


def _warnings(record: CaseRecord) -> list[str]:
    draft = record.draft
    warnings = []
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
    known = roster.from_database()
    site_code = changes.get("site_code", current["site_code"])
    if "site_code" in changes and changes["site_code"] is not None and not known.is_valid_site(site_code):
        raise ApiError(400, "SITE_NOT_FOUND", "地點不在名冊裡", module=MODULE, details={"field": "site_code"})
    asset_id = changes.get("asset_id", current["asset_id"])
    if asset_id is not None and ("asset_id" in changes or "site_code" in changes) \
            and not known.is_valid_asset(asset_id, site_code):
        raise ApiError(400, "ASSET_NOT_FOUND", "設備不在這個地點的名冊裡", module=MODULE,
                       details={"field": "asset_id"})


class _AlreadyReceived(Exception):
    """這則訊息已經收過了（重送的舊訊息）：交易整個放棄，不存、不寫稽核紀錄、不補交。"""


class _DraftChanged(Exception):
    """標記缺資料之前，草稿被別的請求改過了：這次不標記，照最新的草稿重新判斷。"""


def _supply(case_id: str, actor: Actor, change: Callable[[Any, CaseRecord], None]) -> CaseRecord:
    """
    案件在 NEEDS_INFORMATION：報修者送訊息或改欄位就是補交（case_state 的 supply_information → INTAKE_DRAFT）。
    新的報修內容（change）跟改狀態在同一個交易（save=）；只有報修者本人可以，case_state 會檢查。
    """
    request_id = str(uuid4())

    def save(conn) -> dict[str, Any]:
        locked = store.lock(conn, case_id)
        change(conn, locked)
        locked.draft.reopen()
        store.save_draft(conn, locked)
        return {"intake_status": locked.draft.status()}

    case_state.transition(case_id, "supply_information", actor, request_id, module=MODULE,
                          idempotency_key=f"intake-supply:{request_id}", save=save)
    return store.get(case_id)


def _mark_missing_if_exhausted(case_id: str, actor: Actor) -> CaseRecord:
    """
    追問到上限還缺資料（draft.status() 是 needs_information）：標記成 NEEDS_INFORMATION
    （case_state 的 mark_information_missing），稽核紀錄列出缺哪些欄位（docs/06 第 4 節）。
    只有報修者本人送訊息時才會標記。

    用資料庫裡最新的草稿判斷：改狀態時（案件已鎖住）再確認一次草稿還是缺同樣的欄位；
    中間被別的請求改過（例如主管補了欄位），這次不標記，照最新的草稿重新判斷。
    """
    for _ in range(3):
        latest = store.get(case_id)
        if actor.role != "reporter" or latest.case_state != "INTAKE_DRAFT" \
                or latest.draft.status() != "needs_information":
            return latest
        missing = latest.draft.missing_fields()

        def save(conn) -> None:
            locked = store.lock(conn, case_id)
            if locked.draft.status() != "needs_information" or locked.draft.missing_fields() != missing:
                raise _DraftChanged

        request_id = str(uuid4())
        try:
            case_state.transition(case_id, "mark_information_missing", actor, request_id, module=MODULE,
                                  idempotency_key=f"intake-missing:{request_id}", save=save, missing_fields=missing)
        except _DraftChanged:
            continue
        break
    return store.get(case_id)


def _handle_line_events(body: LineWebhookBody, channel: Literal["line", "line_simulator"]) -> SuccessEnvelope:
    """
    真實 LINE 和本機模擬器共用：每個事件交給 line.handle（去重、建立案件、白名單回覆）。
    回應裡不放 LINE 使用者識別值和任何報修內容（docs/01 第 5.5 節）。
    """
    results = []
    for event in body.events:
        result = line.handle(line.normalize_event(event), channel)
        results.append({**result, "delivery": _deliver(event, result, channel).to_data()})
    statuses = {r["delivery"]["status"] for r in results}
    warnings = []
    if "not_configured" in statuses:
        warnings.append(LINE_NOT_CONFIGURED_WARNING)
    if "failed" in statuses:
        warnings.append(LINE_FAILED_WARNING)
    return SuccessEnvelope(
        module=MODULE,
        status="success",
        data={"channel": channel, "received_events": len(body.events), "results": results},
        confidence=None,
        needs_human_review=False,
        warnings=warnings,
        model_version=LINE_VERSION,
    )


def _deliver(event: LineEvent, result: dict[str, Any], channel: str) -> line_api.Delivery:
    """
    把一個事件的回覆送回 LINE，送到了就記下來。模擬器不送；沒有要回的（封鎖、已讀……）或沒有 replyToken 也不送。

    「案件已建立」和「回覆已送到」分開記：LINE 重送同一個事件時，案件不會重建（line.handle 去重）；
    上次已經送到就不再送，上次沒送到就再送一次。replyToken 只能用一次、而且會過期，
    所以重送的事件用 replyToken 送不出去時，改主動推播給同一個 LINE 使用者。
    """
    if channel != "line":
        return line_api.Delivery("skipped", "simulator")
    if line.reply_sent(result["event_id"]):
        return line_api.Delivery("skipped", "duplicate")
    if not result["replies"] or not event.replyToken:
        return line_api.Delivery("skipped", "nothing_to_send")
    delivery = line_api.reply(event.replyToken, result["replies"])
    line_user_id = event.source.userId if event.source else None
    if delivery.status == "failed" and result["duplicate"] and line_user_id:
        pushed = line_api.push(line_user_id, result["replies"])
        delivery = line_api.Delivery("sent", "push") if pushed.status == "sent" else pushed
    if delivery.status == "sent":
        line.mark_reply_sent(result["event_id"])
    return delivery


def _verify_line_signature(body: bytes, signature: str | None) -> None:
    """LINE 的簽章：用 channel secret 對原始內容算 HMAC-SHA256，再 base64（LINE Messaging API 文件）。"""
    secret = os.environ.get("LINE_CHANNEL_SECRET")
    if not secret:
        raise ApiError(503, "LINE_NOT_CONFIGURED", "真實 LINE 還沒設定，請改用本機 LINE 模擬器", module=MODULE)
    expected = base64.b64encode(hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()).decode("ascii")
    if not signature or not hmac.compare_digest(expected, signature):
        raise ApiError(401, "LINE_SIGNATURE_INVALID", "LINE 簽章驗證失敗", module=MODULE)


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
    request_id = str(uuid4())
    record = store.create(actor.actor_id, idempotency_key, actor=actor, request_id=request_id)
    return SuccessEnvelope(
        case_id=record.case_id,
        module=MODULE,
        status="success",
        request_id=request_id,
        data={
            "case_id": record.case_id,
            "intake_id": record.intake_id,
            "case_code": record.case_code,
            "case_state": record.case_state,
            "intake_status": record.draft.status(),
            "schema_version": SCHEMA_VERSION,
            "reporter_id": record.reporter_id,
            "intake_page": line.link_for(record.case_code),
        },
        confidence=None,
        needs_human_review=True,
        warnings=[],
        model_version=RULE_VERSION,
    )


@router.post("/cases/{case_id}/intake/messages", response_model=SuccessEnvelope)
def post_intake_message(case_id: str, body: IntakeMessageRequest,
                        actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """
    收一則報修訊息：用規則版抽取欄位、跟之前的訊息合併，回傳缺漏、矛盾與下一個追問（每次最多一題）。
    只有報修者本人可以送；reporter_id 要跟登入的人一樣（不一樣 403）。
    同一個 message_id 重送只算一次：先認出是重複的，回傳目前的草稿，不存、不寫稽核紀錄，
    在 NEEDS_INFORMATION 也不算補交。存了新訊息就寫稽核紀錄（哪則訊息、改了哪些欄位），跟草稿在同一個交易。
    """
    started = time.perf_counter()
    _ensure_role(actor, CREATE_ROLES, "送出報修訊息")
    if body.reporter_id != actor.actor_id:
        raise ApiError(403, "ACTOR_MISMATCH", "reporter_id 要跟登入的帳號一樣，不能用別人的身分報修", module=MODULE)
    if body.sent_at.tzinfo is None:
        raise ApiError(400, "INVALID_REQUEST", "sent_at 要帶時區，例如 2026-09-21T09:10:00+08:00",
                       module=MODULE, details={"fields": [{"field": "body.sent_at"}]})
    request_id = str(uuid4())

    def apply(conn, record: CaseRecord) -> None:
        if body.message_id in record.draft.message_ids:   # 鎖住案件後再確認一次：同一則同時送兩次
            raise _AlreadyReceived
        before = record.draft.output_fields()
        record.draft.apply_message(body.message_id, body.text, body.sent_at)
        after = record.draft.output_fields()
        changed = [name for name in after if after[name] != before[name]]
        audit.append(conn, MODULE, audit.new_event(
            case_id, "add_intake_message", actor, {name: before[name] for name in changed},
            {name: after[name] for name in changed}, request_id, details={"message_id": body.message_id}))

    current = _record(case_id, actor)
    if body.message_id in current.draft.message_ids:
        return _draft_envelope(current, started)
    try:
        if current.case_state == "NEEDS_INFORMATION":
            return _draft_envelope(_supply(case_id, actor, apply), started)
        with db.connect() as conn, conn.transaction():
            record = store.lock(conn, case_id)
            _ensure_editable(record)
            apply(conn, record)
            store.save_draft(conn, record)
    except _AlreadyReceived:
        return _draft_envelope(store.get(case_id), started)
    return _draft_envelope(_mark_missing_if_exhausted(case_id, actor), started)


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
    改了哪些欄位、改前改後，寫進稽核紀錄（docs/01 第 5.1 節），跟草稿在同一個交易。
    """
    started = time.perf_counter()
    _ensure_role(actor, EDIT_ROLES, "修改報修草稿")
    current = _record(case_id, actor)
    changes = body.fields.model_dump(mode="json", exclude_unset=True)
    if not changes:
        raise ApiError(400, "INTAKE_NO_CHANGES", "沒有要修改的欄位", module=MODULE)
    request_id = str(uuid4())

    def apply(conn, record: CaseRecord) -> None:
        _validate_manual(changes, record)
        before = {name: record.draft.output_fields()[name] for name in changes}
        record.draft.apply_manual(changes, actor.actor_id, actor.role)
        after = {name: record.draft.output_fields()[name] for name in changes}
        audit.append(conn, MODULE, audit.new_event(case_id, "patch_intake", actor, before, after, request_id))

    if current.case_state == "NEEDS_INFORMATION":   # 補交只有報修者本人可以，主管會被 case_state 擋 403
        return _draft_envelope(_supply(case_id, actor, apply), started)
    with db.connect() as conn, conn.transaction():
        record = store.lock(conn, case_id)
        _ensure_editable(record)
        apply(conn, record)
        store.save_draft(conn, record)
    return _draft_envelope(record, started)


@router.post("/cases/{case_id}/intake/submit", response_model=SuccessEnvelope)
def submit_intake(case_id: str, body: IntakeSubmitRequest, actor: Actor = Depends(current_actor),
                  idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> SuccessEnvelope:
    """
    驗證必要欄位（docs/01 第 4.3 節），通過才送出分析：INTAKE_DRAFT → PENDING_ANALYSIS
    （app/common/case_state.py 的 submit_intake）。同一個交易裡把欄位存進共用的 case_inputs
    （case_input_id 就是 intake_id；再送出 version 加一），M5 用 intake_id 讀。地點、設備對照共用名冊。
    只有報修者本人可以送出。還缺資料或有矛盾回 409，並列出原因。
    已經送出的再送一次，回傳目前的結果，不會再改一次。
    """
    started = time.perf_counter()
    _ensure_role(actor, CREATE_ROLES, "送出報修")
    record = _record(case_id, actor)
    if record.draft.submitted and record.case_state != "INTAKE_DRAFT":
        return _draft_envelope(record, started)
    _ensure_editable(record)
    request_id = str(uuid4())
    known = roster.from_database()

    def save(conn):
        locked = store.lock(conn, case_id)
        blockers = locked.draft.submit_blockers(known)
        if blockers:
            raise ApiError(409, "INTAKE_INCOMPLETE", "報修資料還不完整，不能送出分析", module=MODULE,
                           details={"missing_fields": locked.draft.missing_fields(),
                                    "conflicts": sorted(locked.draft.conflicts), "submit_blockers": blockers})
        locked.draft.submitted, locked.draft.asked = True, None
        store.save_draft(conn, locked)
        return {"case_input_id": locked.intake_id, "version": store.upsert_case_input(conn, locked)}

    try:
        case_state.transition(case_id, "submit_intake", actor, request_id, module=MODULE,
                              idempotency_key=idempotency_key or f"intake-submit:{request_id}", save=save)
    except ApiError as error:
        latest = store.get(case_id)
        if error.status_code == 409 and latest.draft.submitted:   # 同時按兩次：第二次回傳目前的結果
            return _draft_envelope(latest, started)
        raise
    return _draft_envelope(store.get(case_id), started)


@router.post("/integrations/line/webhook", response_model=SuccessEnvelope)
async def line_webhook(request: Request,
                       x_line_signature: str | None = Header(default=None, alias="X-Line-Signature")) -> SuccessEnvelope:
    """
    真實 LINE Official Account 的 webhook。LINE 平台送來的請求沒有 Demo 登入，靠簽章確認來源：
    .env 沒設定 LINE_CHANNEL_SECRET 回 503（改用模擬器）；簽章不對回 401，內容完全不處理。
    驗簽章要用原始的 bytes，所以不讓 FastAPI 先解析。
    """
    raw = await request.body()
    _verify_line_signature(raw, x_line_signature)
    try:
        body = LineWebhookBody.model_validate_json(raw)
    except ValidationError:
        raise ApiError(400, "LINE_EVENT_INVALID", "LINE 事件格式不正確", module=MODULE)
    return _handle_line_events(body, "line")


@router.post("/integrations/line/notifications/dispatch", response_model=SuccessEnvelope)
def dispatch_notifications(actor: Actor = Depends(current_actor),
                           idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> SuccessEnvelope:
    """
    把 M5 放進 notifications 表、還沒送到的狀態通知送出去（notify.py）：只送案件代碼、簡化狀態、內部連結三格。
    送到了 sent；送不出去 failed、attempts 加一、last_error 寫原因，之後再按會重試（試滿 5 次就不再試）。
    主管或 Demo 管理可以按（也可以用指令 python -m app.modules.intake.notify）。
    接受 Idempotency-Key（docs/06 第 5.1 節）：同一個人用同一個 key 重送，回傳第一次的結果，不會再送一次。
    回應只有每一筆通知的 ID 和結果，不放 LINE 使用者識別值、案件代碼。
    """
    _ensure_role(actor, DISPATCH_ROLES, "送出狀態通知")
    data = notify.dispatch_once(actor, idempotency_key)
    return SuccessEnvelope(module=MODULE, status="success", data=data, confidence=None,
                           needs_human_review=False, warnings=[], model_version=LINE_VERSION)


@router.post("/integrations/line-simulator/events", response_model=SuccessEnvelope)
def line_simulator_events(body: LineWebhookBody) -> SuccessEnvelope:
    """
    本機 LINE 模擬器：送跟真實 LINE 一樣格式的事件（含 webhookEventId），走同一個 _handle_line_events。
    LINE 或外網不能用時，展示改用這裡（docs/01 第 10 節）。不用簽章：只在本機展示用。
    """
    return _handle_line_events(body, "line_simulator")
