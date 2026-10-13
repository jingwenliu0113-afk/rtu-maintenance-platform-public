"""
M5 工單流程 — 展示頁面（docs/05 第 8 節）

- 主管頁 /demo/supervisor/work-orders：左邊依狀態分成佇列（待核准在最上面）；點一張工單看詳細：
  案件摘要、警告、上游證據版本、原始草稿與人工修改的差異、技師的完工回報、可以做的操作、稽核時間線（可篩選）
  M3 頁面的「前往 M5 主管工單」會帶 ?case_id=…&fault_analysis_id=… 過來：上面多一塊交接區，
  看得到這筆分析、建立工單還缺哪些上游資料；資料齊了就在交接區產生建議、建立草稿（docs/03 第 7 節、docs/05 第 5.2～5.3 節）
- 技師頁 /demo/technician/work-orders：只列出指派給登入技師的工單；開始作業、填檢查清單與處理紀錄、送交驗證
- 主管逐案審核頁 /demo/supervisor/suggestion-reviews（組長 10/13）：development 試跑時兩種方法產生的建議，
  逐案列成「草稿 A／B」（不顯示哪一份是 AI）、同一套判準，主管改了才改、寫理由，沒改也要確認（review.py）

寫法（跟 API 用同一套規則，不另外寫一份）：
- 畫面上的資料用 store.py 的查詢函式讀，跟 API 一樣；「技師只看得到自己的工單」這類權限只寫一次。
- 畫面上出現哪些按鈕，照 state_machine.RULES 決定。按鈕送出時由瀏覽器呼叫 router.py 的 API（app/web 的 api-form），
  狀態機、角色、Idempotency-Key、expected_version 一律由伺服器檢查：畫面沒有按鈕，不代表伺服器就不擋。
- 頁面網址不在 /api 底下，也不出現在 API 文件裡（docs/06 第 2.1 節）。
"""

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse

from app import web
from app.common.auth import DEMO_ACCOUNTS, Actor
from app.common.errors import ApiError
from app.modules.work_order import review, store, upstream
from app.modules.work_order.baseline import FAULT_RULES
from app.modules.work_order.state_machine import RULES

pages = APIRouter(tags=["M5 工單決策（頁面）"])
templates = web.templates_for(Path(__file__).parent / "templates")

# 主管頁左邊的佇列：(代號, 名稱, 包含哪些案件狀態)。待核准放最上面。
QUEUES = [
    ("pending_approval", "待核准", ("PENDING_SUPERVISOR_APPROVAL",)),
    ("to_assign", "待指派", ("APPROVED",)),
    ("in_progress", "作業中", ("ASSIGNED", "IN_PROGRESS")),
    ("to_verify", "待驗證", ("PENDING_VERIFICATION",)),
    ("returned", "退回補件中", ("NEEDS_INFORMATION", "INTAKE_DRAFT", "PENDING_ANALYSIS")),
    ("finished", "已結束", ("CLOSED", "REJECTED")),
]

ACTION_LABELS = {
    "decision_suggestion": "產生決策建議",
    "create_draft": "建立草稿",
    "edit_draft": "修改草稿",
    "request_more_information": "退回補件",
    "approve": "核准",
    "reject": "拒絕",
    "assign": "指派",
    "start_work": "開始作業",
    "submit_for_verification": "送交驗證",
    "verify_and_close": "驗證結案",
    "return_to_work": "退回重做",
    "security_rejection": "被擋下的操作",
    "read_case": "查看案件",  # 共用案件頁擋下的查看，也在同一條稽核紀錄裡
}
PRIORITY_LABELS = {"low": "低", "medium": "中", "high": "高", "critical": "緊急"}
FIELD_LABELS = {
    "title": "標題",
    "priority": "優先級",
    "description": "說明",
    "recommended_actions": "建議處置",
    "safety_notes": "安全注意事項",
}
RECORD_LABELS = {
    "intake": "M1 報修",
    "evidence": "M2 照片證據",
    "fault_analysis": "M3 故障分析",
    "knowledge_answer": "M4 查手冊",
}
# 沒有按鈕可以按的時候，告訴主管現在在等什麼
WAITING_MESSAGES = {
    "ASSIGNED": "已指派，等技師開始作業。",
    "IN_PROGRESS": "技師作業中，等技師送交驗證。",
    "CLOSED": "已驗證結案，內容唯讀封存。",
    "REJECTED": "已拒絕，案件終止，內容不能再改。",
    "NEEDS_INFORMATION": "已退回補件，等報修人補完資料、重新產生草稿。",
    "INTAKE_DRAFT": "已退回補件，等報修人補完資料、重新產生草稿。",
    "PENDING_ANALYSIS": "補件後重新分析中，等系統重新產生草稿。",
}
# 主管驗證結案時一定會有的檢查項目
FINAL_CHECK = "現場確認設備恢復正常"
# 模型／備援篩選的兩個特別選項
FALLBACK_ONLY = "fallback"
NO_MODEL = "none"

def origin_label(origin: dict[str, Any] | None) -> str:
    """草稿是怎麼來的（docs/05 第 10 節：用了備援要標示出來）；建立時改掉建議的內容，也寫出改了什麼。"""
    if not origin:
        return "主管自己填寫"
    if origin.get("fallback_used"):
        label = "固定模板（AI 無法使用或輸出不合格，已改用備援）"
    elif origin.get("method") == "llm":
        label = f"AI 建議（{(origin.get('model_version') or '').split('@')[0]}）"
    else:
        label = "規則版"
    changed = origin.get("changed_fields") or []
    return label + ("；建立時改了：" + "、".join(FIELD_LABELS[name] for name in changed) if changed else "")


def confidence_label(work_order: dict[str, Any]) -> str:
    """信心分數：規則版和 AI 版都沒有校準過的分數，不虛構（docs/05 第 5.2 節）。說明要跟草稿來源一致。"""
    if work_order.get("confidence") is not None:
        return f"{work_order['confidence']:.2f}"
    origin = work_order.get("origin")
    if not origin:
        return "主管自己填寫的草稿沒有信心分數"
    if origin.get("method") == "llm" and not origin.get("fallback_used"):
        return "AI 版沒有校準過的信心分數（不虛構）"
    return "規則版沒有信心分數（不虛構）"


templates.env.filters.update(
    action_label=lambda action: ACTION_LABELS.get(action, action or ""),
    priority_label=lambda priority: PRIORITY_LABELS.get(priority, priority or ""),
    record_label=lambda record_type: RECORD_LABELS.get(record_type, record_type or ""),
    origin_label=origin_label,
    confidence_label=confidence_label,
    # M3 判斷不出來時存 label="unknown"（拒答），跟沒有 label 一樣顯示「無法判定」
    fault_name=lambda label: FAULT_RULES.get(label or "", {}).get(
        "name", "無法判定（unknown）" if label in (None, "", "unknown") else label),
)
templates.env.globals.update(
    priority_labels=PRIORITY_LABELS,
    waiting_messages=WAITING_MESSAGES,
    FALLBACK_ONLY=FALLBACK_ONLY,
    NO_MODEL=NO_MODEL,
)


# ---------- 畫面要用的整理（不改資料） ----------

def allowed_actions(state: str, role: str) -> list[str]:
    """狀態機允許這個角色在這個狀態做的動作；畫面只顯示這些按鈕。建立草稿由系統做，不在頁面上。"""
    return [action for action, (required_state, _, roles) in RULES.items()
            if required_state == state and role in roles and action != "create_draft"]


def group_queues(work_orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"key": key, "label": label, "orders": [order for order in work_orders if order["case_state"] in states]}
            for key, label, states in QUEUES]


def handoff_view(case_id: str, fault_analysis_id: str, actor: Actor) -> dict[str, Any]:
    """
    從 M3 頁面一鍵交接過來（?case_id=…&fault_analysis_id=…）。先確認這筆分析屬於這個案件：
    不是的話跟找不到一樣，不顯示內容、也不透露它在哪個案件（docs/06 第 5.2 節）。
    再列出建立工單要用的 M1 報修、M4 回答有沒有、這個案件有沒有工單、用這筆分析產生的最新建議。
    """
    try:
        analysis = upstream.get("fault_analysis", fault_analysis_id, case_id)
    except ApiError:
        return {"found": False}
    work_orders = store.list_case_work_orders(analysis["case_id"], actor)
    return {
        "found": True,
        "case_id": analysis["case_id"],
        "analysis": analysis,
        "intakes": upstream.list_for_case("intake", analysis["case_id"]),
        "answers": upstream.list_for_case("knowledge_answer", analysis["case_id"]),
        "work_order": work_orders[0] if work_orders else None,
        "suggestion": None if work_orders else store.latest_suggestion(analysis["case_id"], analysis["id"]),
    }


def draft_diff(work_order: dict[str, Any]) -> list[dict[str, Any]]:
    """原始草稿（建立時的內容，原樣保留）跟目前內容不一樣的欄位。"""
    original = work_order.get("original_output") or {}
    return [{"field": name, "label": FIELD_LABELS[name], "before": original.get(name), "after": work_order.get(name)}
            for name in store.EDITABLE_FIELDS if original.get(name) != work_order.get(name)]


def filter_events(events: list[dict[str, Any]], actor_id: str | None = None, action: str | None = None,
                  model: str | None = None) -> list[dict[str, Any]]:
    """稽核時間線的篩選：操作人、動作、模型／備援（docs/05 第 8 節）。沒選的條件不篩。"""
    def keep(event: dict[str, Any]) -> bool:
        if actor_id and event["actor_id"] != actor_id:
            return False
        if action and event["action"] != action:
            return False
        if model == FALLBACK_ONLY:
            return bool(event.get("fallback_used"))
        if model == NO_MODEL:
            return not event.get("model_version")
        return not model or event.get("model_version") == model

    return [event for event in events if keep(event)]


def timeline_filters(events: list[dict[str, Any]]) -> dict[str, list[str]]:
    """篩選選單的選項：時間線裡出現過的操作人、動作、模型（照出現的順序）。"""
    return {
        "actors": list(dict.fromkeys(event["actor_id"] for event in events)),
        "actions": list(dict.fromkeys(event["action"] for event in events)),
        "models": list(dict.fromkeys(event["model_version"] for event in events if event.get("model_version"))),
    }


def technician_checklist(work_order: dict[str, Any]) -> list[str]:
    """技師的檢查清單：建議處置加上安全注意事項，做完、通過的打勾。"""
    return list(dict.fromkeys(work_order["recommended_actions"] + work_order["safety_notes"])) or ["依工單完成處理"]


def verification_checklist(work_order: dict[str, Any]) -> list[str]:
    """主管的驗證清單：建議處置，加上「現場確認設備恢復正常」。"""
    return list(dict.fromkeys(work_order["recommended_actions"] + [FINAL_CHECK]))


# ---------- 頁面 ----------

@pages.get("/demo/supervisor/work-orders", response_class=HTMLResponse, include_in_schema=False)
def supervisor_page(request: Request, work_order_id: str | None = None, confirm: str | None = None,
                    actor_filter: str | None = Query(None, alias="actor"), action: str | None = None,
                    model: str | None = None, case_id: str | None = None,
                    fault_analysis_id: str | None = None) -> HTMLResponse:
    """
    主管頁。?work_order_id= 點開一張工單；?confirm=approve 是核准前的確認畫面；
    ?actor=、?action=、?model= 篩選稽核時間線；?case_id=&fault_analysis_id= 是從 M3 頁面交接過來（handoff_view）。
    """
    actor = web.page_actor(request)
    if actor is None or actor.role != "supervisor":
        return web.role_required(request, actor, "主管")

    context: dict[str, Any] = {"queues": group_queues(store.list_work_orders(actor)), "selected": None,
                               "not_found": False, "handoff": None}
    status_code = 200
    if case_id and fault_analysis_id:
        context["handoff"] = handoff_view(case_id, fault_analysis_id, actor)
        if not context["handoff"]["found"]:
            status_code = 404
    if work_order_id:
        try:
            selected = store.get_work_order(work_order_id, actor)
        except ApiError as error:
            if error.status_code != 404:
                raise
            context["not_found"], status_code = True, 404
        else:
            _, events = store.list_audit_events(selected["work_order_id"], actor)
            actions = allowed_actions(selected["case_state"], actor.role)
            context.update(
                selected=selected,
                actions=actions,
                confirming=confirm == "approve" and "approve" in actions,
                diff=draft_diff(selected),
                edits=[event for event in events if event["action"] == "edit_draft"],
                technicians=[account for account in DEMO_ACCOUNTS.values() if account.role == "technician"],
                verification_items=verification_checklist(selected),
                timeline=filter_events(events, actor_filter, action, model),
                filters=timeline_filters(events),
                chosen={"actor": actor_filter or "", "action": action or "", "model": model or ""},
            )
    return templates.TemplateResponse(request, "work_order/supervisor.html", context, status_code=status_code)


# 技師頁的排序：要動手的放前面
_TECHNICIAN_ORDER = {"IN_PROGRESS": 0, "ASSIGNED": 1, "PENDING_VERIFICATION": 2}


@pages.get("/demo/technician/work-orders", response_class=HTMLResponse, include_in_schema=False)
def technician_page(request: Request) -> HTMLResponse:
    """技師頁：只列出指派給登入技師的工單（查詢跟 API 一樣，只回傳自己的）。沒有結案按鈕。"""
    actor = web.page_actor(request)
    if actor is None or actor.role != "technician":
        return web.role_required(request, actor, "技師")

    work_orders = sorted(store.list_work_orders(actor), key=lambda order: _TECHNICIAN_ORDER.get(order["case_state"], 3))
    cards = [{"order": order, "actions": allowed_actions(order["case_state"], actor.role),
              "checklist": technician_checklist(order)} for order in work_orders]
    return templates.TemplateResponse(request, "work_order/technician.html", {"cards": cards})


# ---------- 主管逐案審核（M5 比較用；組長 10/12、10/13） ----------

def review_cases(run: dict[str, Any]) -> list[dict[str, Any]]:
    """審核頁的每個案件：報修、故障分析、手冊回答給主管對照；兩份建議叫草稿 A／B（不顯示方法），附上已審的紀錄。"""
    cases = review.reviewable_cases(run)
    ids = [row["results"][method]["decision_suggestion_id"] for row in cases for method in review.compare.METHODS]
    saved = review.reviews_for(ids)
    shown = []
    for row in cases:
        upstream_row = row["upstream"]
        case_id = upstream_row["case_id"]
        try:
            answer = upstream.get("knowledge_answer", upstream_row["knowledge_answer_id"], case_id)["data"]
        except ApiError:
            answer = {}
        drafts = []
        for letter, method in zip("AB", review.blind_order(case_id)):
            suggestion_id = row["results"][method]["decision_suggestion_id"]
            suggestion = store.get_suggestion(case_id, suggestion_id)
            drafts.append({"letter": letter, "suggestion_id": suggestion_id, "review": saved.get(suggestion_id),
                           "fields": {name: suggestion.get(key) for name, key in review.FIELDS.items()}})
        shown.append({"comparison_case_id": row["comparison_case_id"], "case_id": case_id,
                      "m1": upstream_row.get("m1_fields") or {}, "m3": upstream_row.get("m3") or {},
                      "m4_query": upstream_row.get("m4_query"), "m4_status": (upstream_row.get("m4") or {}).get("answer_status"),
                      "m4_answer": answer.get("answer"), "drafts": drafts})
    return shown


@pages.get("/demo/supervisor/suggestion-reviews", response_class=HTMLResponse, include_in_schema=False)
def suggestion_review_page(request: Request, run: str | None = None) -> HTMLResponse:
    """主管逐案審核頁。?run= 選哪一份 development 試跑結果（預設最新一份）。"""
    actor = web.page_actor(request)
    if actor is None or actor.role != "supervisor":
        return web.role_required(request, actor, "主管")
    runs = review.development_runs()
    path = next((item for item in runs if item.name == run), None) if run else (runs[0] if runs else None)
    context: dict[str, Any] = {"runs": [item.name for item in runs], "run_name": path.name if path else None,
                               "cases": [], "criteria": review.CRITERIA, "field_labels": review.FIELD_LABELS}
    if path is not None:
        context["cases"] = review_cases(json.loads(path.read_text(encoding="utf-8")))
    drafts = [draft for case in context["cases"] for draft in case["drafts"]]
    context.update(total=len(drafts), reviewed=sum(draft["review"] is not None for draft in drafts))
    return templates.TemplateResponse(request, "work_order/review.html", context,
                                      status_code=404 if run and path is None else 200)
