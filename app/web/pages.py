"""
整合頁（docs/06 第 9 節第 9 步、docs/08 第 3 週；組長負責）

一個案件從報修到結案，在同一頁看完：
- 案件摘要與總處理時間
- M1～M5 各模組的輸出（資料來自共用案件頁 app/common/cases.py，只列重點欄位）
- 人工決策：主管、技師、報修者做了什麼、什麼時候、寫了什麼備註（系統 Agent 做的不算）
- 每個狀態停了多久
- 完整時間線：五個模組寫進同一條稽核紀錄（app/common/audit.py），並做防竄改檢查

網址：/demo/cases（最近的案件）、/demo/cases/{case_id}（一個案件）。只給看得到全部案件的主管、稽核看。
"""

from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app import web
from app.common import audit, cases, llm
from app.common.errors import ApiError
from app.web import ai_summary

pages = APIRouter()

# 整合頁的範本在共用的 templates/integration/；自己一份環境，才能加整合頁用的篩選器
templates = web.templates_for(web.TEMPLATES_DIR)

READ_ROLES = ("supervisor", "auditor")
# 到了這兩個狀態，案件就結束了（docs/06 第 4 節）
FINISHED = {"CLOSED": "從建立到結案", "REJECTED": "從建立到拒絕"}
# 人做的決定（系統 Agent 做的、被擋下的操作不算）
HUMAN_ROLES = ("reporter", "supervisor", "technician")
NOT_DECISIONS = ("security_rejection", "read_case")

# 稽核紀錄裡的模組代號 → 畫面上的名稱（代號照 app/common/schemas.py 的 ModuleName）
MODULE_LABELS = {
    "intake": "M1 報修受理",
    "evidence_ocr": "M2 照片辨識",
    "rtu_fault_analysis": "M3 故障分析",
    "maintenance_knowledge_rag": "M4 查手冊",
    "work_order_decision": "M5 工單流程",
    "common": "共用",
}
# 動作的中文名稱（時間線、人工決策用）
ACTION_LABELS = {
    "submit_intake": "送出報修",
    "mark_information_missing": "標記缺少資料",
    "supply_information": "補交資料",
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
    "read_case": "查看案件",
}


# ---------- 處理時間 ----------

def format_duration(seconds: float) -> str:
    """秒數寫成好讀的樣子：不到 1 秒、5 秒、12 分 5 秒、1 小時 2 分 5 秒。"""
    total = int(seconds)
    if total < 1:
        return "不到 1 秒"
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    parts = ([f"{hours} 小時"] if hours else []) + ([f"{minutes} 分"] if hours or minutes else []) + [f"{secs} 秒"]
    return " ".join(parts)


def state_durations(created_at: str, transitions: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """
    每個狀態停了多久（秒）：從進入這個狀態，到下一次狀態轉移。
    第一個狀態從案件建立開始算；結案、拒絕之後不算；還沒結束的狀態算到現在（ongoing=True）。
    還沒有任何狀態轉移時，看不出一開始是什麼狀態，回傳空的。
    """
    if not transitions:
        return []
    durations = []
    start, state = datetime.fromisoformat(created_at), transitions[0]["from_state"]
    for transition in transitions:
        moment = datetime.fromisoformat(transition["created_at"])
        durations.append({"state": state, "seconds": (moment - start).total_seconds(), "ongoing": False})
        start, state = moment, transition["to_state"]
    if state not in FINISHED:
        durations.append({"state": state, "seconds": (now - start).total_seconds(), "ongoing": True})
    return durations


def _total_time(case: dict[str, Any], transitions: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """總處理時間：結束了就算到結案（或拒絕）那一刻，還沒結束算到現在。"""
    last = transitions[-1] if transitions else None
    finished = last is not None and last["to_state"] in FINISHED
    end = datetime.fromisoformat(last["created_at"]) if finished else now
    return {"label": FINISHED[last["to_state"]] if finished else "到目前為止",
            "seconds": (end - datetime.fromisoformat(case["created_at"])).total_seconds()}


# ---------- 人工決策 ----------

def _human_decisions(events: list[tuple[str, dict[str, Any]]], work_order: dict[str, Any] | None) -> list[dict[str, Any]]:
    """人做的決定和操作，配上當時寫的備註（備註存在工單裡，照動作和人對回去；修改草稿用修改理由）。"""
    notes = list((work_order or {}).get("notes") or [])
    decisions = []
    for module, event in events:
        if event["role"] not in HUMAN_ROLES or event["action"] in NOT_DECISIONS:
            continue
        note = next((item for item in notes if (item["action"], item["by"]) == (event["action"], event["actor_id"])),
                    None)
        if note:
            notes.remove(note)
        decisions.append({"module": module, "event": event,
                          "note": note["note"] if note else event.get("edit_reason")})
    return decisions


templates.env.filters.update(
    module_label=lambda module: MODULE_LABELS.get(module, module or ""),
    action_label=lambda action: ACTION_LABELS.get(action, action or ""),
    duration=format_duration,
)


# ---------- 頁面 ----------

@pages.get("/demo/cases", response_class=HTMLResponse, include_in_schema=False)
def case_list(request: Request, case_id: str | None = None):
    """最近的案件，點進去看整合頁；上方輸入案件編號可以直接跳過去。"""
    actor = web.page_actor(request)
    if actor is None or actor.role not in READ_ROLES:
        return web.role_required(request, actor, "主管或稽核")
    if case_id:
        return RedirectResponse(f"/demo/cases/{quote(case_id.strip(), safe='')}", status_code=303)
    return templates.TemplateResponse(request, "integration/cases.html", {"cases": cases.list_recent()})


def _render_case(request: Request, view: dict[str, Any], **extra: Any):
    """整合頁的內容（GET 和「產生 AI 摘要」的 POST 都用這個）。"""
    now = datetime.now(timezone.utc)
    events = audit.list_with_module(view["case"]["case_id"])
    return templates.TemplateResponse(request, "integration/case.html", {
        "view": view,
        "total": _total_time(view["case"], view["state_transitions"], now),
        "durations": state_durations(view["case"]["created_at"], view["state_transitions"], now),
        "decisions": _human_decisions(events, view["work_order"]),
        "events": events,
        "chain_ok": audit.verify_chain([event for _, event in events]),
        **extra,
    })


def _load_view(request: Request, case_id: str):
    """登入與角色檢查、讀案件視圖。回傳 (view, None) 或 (None, 要回的 Response)。"""
    actor = web.page_actor(request)
    if actor is None or actor.role not in READ_ROLES:
        return None, web.role_required(request, actor, "主管或稽核")
    try:
        return cases.get_case_view(case_id, actor), None
    except ApiError as error:
        if error.status_code != 404:
            raise
        return None, templates.TemplateResponse(request, "integration/not_found.html", {"case_id": case_id},
                                                status_code=404)


@pages.get("/demo/cases/{case_id}", response_class=HTMLResponse, include_in_schema=False)
def case_page(request: Request, case_id: str):
    """一個案件的整合頁。"""
    view, response = _load_view(request, case_id)
    if response is not None:
        return response
    return _render_case(request, view)


@pages.post("/demo/cases/{case_id}/ai-summary", response_class=HTMLResponse, include_in_schema=False)
def case_ai_summary(request: Request, case_id: str):
    """
    按「產生 AI 摘要」：用本機模型把這個案件的紀錄整理成最多 6 句（app/web/ai_summary.py）。
    只讀、不寫入資料庫；模型沒開或輸出不合格，頁面照樣顯示，只在摘要那一段說明。
    """
    view, response = _load_view(request, case_id)
    if response is not None:
        return response
    try:
        return _render_case(request, view, ai_summary=ai_summary.generate(view))
    except llm.LLMUnavailable as error:
        return _render_case(request, view, ai_summary_error=f"AI 未啟動：{error.message}（請先開本機模型再試）")
    except llm.LLMOutputInvalid:
        return _render_case(request, view, ai_summary_error="AI 這次的輸出不合格，沒有顯示；請再按一次")
