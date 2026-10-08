"""
M1 報修受理 — 展示頁面（docs/01 第 8 節）

- 本機 LINE 模擬器頁 /demo/intake/line-simulator：跟真實 LINE webhook 走同一套處理（docs/01 第 8 節第 2 點）。
- 評估頁 /demo/intake/evaluation：規則版、固定順序 baseline、AI 離線比較的指標、追問次數、錯誤案例與版本（docs/01 第 8 節第 3 點）。
- 內部報修頁 /demo/intake：聊天輸入和結構化表單並存（docs/01 第 3 節第 1 點）。
  左邊是對話與下一個追問；右邊是欄位卡片（值、來源原句、信心、缺漏或矛盾、人工修改）和送出分析。
  /demo/intake?case_code=案件代碼 打開那個案件：LINE 回覆和 M5 的狀態通知都連到這裡（tasks/M1 第 4 步，已跟 M5 說好）。

寫法跟 M5、M4 一樣：
- 畫面上的資料跟 API 用同一份（store.py、draft.py 的 to_data），「報修者只看得到自己的案件」這類規則只寫一次。
- 按鈕送出時由瀏覽器呼叫 router.py 的 API；能不能做、狀態對不對，一律由伺服器檢查。畫面沒有按鈕，不代表伺服器就不擋。
- 頁面網址不在 /api 底下，也不出現在 API 文件裡（docs/06 第 2.1 節）。
"""

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from data_factory.common import read_jsonl

from app import web
from app.modules.intake import baseline, evaluate, line, roster
from app.modules.intake.draft import ASK_ORDER, FIELD_LABELS, IMPACT_DEFINITIONS
from app.modules.intake.roster import SITES
from app.modules.intake.router import DISPATCH_ROLES, EDIT_ROLES, VIEW_ROLES
from app.modules.intake.store import CaseRecord, store

pages = APIRouter(tags=["M1 報修受理（頁面）"])
templates = web.templates_for(Path(__file__).parent / "templates")

# 欄位卡片的順序：跟追問順序一樣，設備描述接在設備編號後面
CARD_ORDER = [*ASK_ORDER[:3], "asset_description", *ASK_ORDER[3:]]
INTAKE_STATUS_LABELS = {
    "collecting": "收集中",
    "ready_to_submit": "可以送出",
    "needs_information": "需要補充資料",
    "submitted": "已送出分析",
}
IMPACT_LABELS = {"none": "沒影響", "low": "輕微", "medium": "中", "high": "嚴重", "unknown": "不知道"}
SAFETY_LABELS = {True: "有", False: "沒有", None: "還不確定"}
PRECISION_LABELS = {"day": "只知道日期", "approx": "大約時間", "manual": "人工填寫"}


def _display(name: str, value: Any, data: dict[str, Any]) -> str:
    """欄位值給人看的樣子。"""
    if name == "safety_concern":
        return SAFETY_LABELS[value]
    if name == "observed_at":
        if value is None:
            return "時間未知" if "observed_at" not in data["missing_fields"] else ""
        shown = web.taipei_time(value)[:16]
        precision = data.get("observed_at_precision")
        return f"{shown[:10]}（{PRECISION_LABELS['day']}）" if precision == "day" else shown
    if value is None:
        return ""
    if name == "site_code":
        return f"{value} {SITES.get(value, '')}".strip()
    if name == "impact_level":
        return f"{IMPACT_LABELS.get(value, value)}（{value}）"
    return str(value)


def _cards(data: dict[str, Any]) -> list[dict[str, Any]]:
    conflicts = {item["field"]: item["values"] for item in data["conflicts"]}
    cards = []
    for name in CARD_ORDER:
        value = data["fields"][name]
        if name in conflicts:
            status, badge = "前後說法不一致", "text-bg-danger"
        elif name in data["manual_overrides"]:
            status, badge = "人工修改", "text-bg-primary"
        elif name in data["missing_fields"]:
            status, badge = "缺少", "text-bg-warning"
        elif value is None and name == "asset_description":
            status = "有設備編號就不用" if data["fields"]["asset_id"] else "不知道編號時才需要"
            badge = "text-bg-light border"
        elif value is None and name not in ("observed_at", "safety_concern"):
            status, badge = "還沒有", "text-bg-light border"
        else:
            status, badge = "已填", "text-bg-success"
        cards.append({
            "name": name,
            "label": FIELD_LABELS[name],
            "display": _display(name, value, data),
            "status": status,
            "badge": badge,
            "confidence": data["field_confidence"].get(name),
            "sources": data["field_sources"].get(name, []),
            "conflict": conflicts.get(name, []),
            "override": data["manual_overrides"].get(name),
            "asking": data["next_question_field"] == name,
        })
    return cards


def _visible(record: CaseRecord | None, actor) -> CaseRecord | None:
    """報修者只看得到自己的案件；別人的案件當作找不到（跟 API 一樣，不洩漏案件存不存在）。"""
    if record is None or (actor.role == "reporter" and record.reporter_id != actor.actor_id):
        return None
    return record


@pages.get("/demo/intake", response_class=HTMLResponse, include_in_schema=False)
def intake_page(request: Request, case_code: str | None = None):
    actor = web.page_actor(request)
    if actor is None or actor.role not in VIEW_ROLES:
        return web.role_required(request, actor, "報修者、主管或稽核")

    record = store.get_by_code(case_code) if case_code else None
    # 從 LINE 開始的案件還沒有報修者：第一個登入打開連結的報修者就是他（docs/01 第 3 節第 6 點）
    claimed_now = bool(record and record.reporter_id is None and actor.role == "reporter"
                       and store.claim(record, actor, str(uuid4())))
    record = _visible(record, actor)
    recent = store.recent(reporter_id=actor.actor_id if actor.role == "reporter" else None)
    context: dict[str, Any] = {
        "case_code": case_code,
        "record": record,
        "recent": [{"case_code": r.case_code, "case_state": r.case_state, "created_at": r.created_at.isoformat(),
                    "reporter_id": r.reporter_id, "intake_status": r.draft.status(),
                    "symptom": r.draft.output_fields()["symptom_summary"]} for r in recent],
        "can_create": actor.role == "reporter",
        "status_labels": INTAKE_STATUS_LABELS,
        "field_labels": FIELD_LABELS,
    }
    if record is None:
        return templates.TemplateResponse(request, "intake/index.html", context,
                                          status_code=404 if case_code else 200)

    data = record.draft.to_data(record.intake_id, record.case_code, record.case_state)
    known = roster.from_database()   # 地點、設備選單讀共用的 sites、assets（第 8 步）
    site_assets = known.assets.get(data["fields"]["site_code"]) or (known.assets[min(known.assets)]
                                                                     if known.assets else frozenset())
    editable = record.case_state == "INTAKE_DRAFT"
    is_owner = actor.role == "reporter" and record.reporter_id == actor.actor_id
    # 需要補充資料：報修者本人送訊息或改欄位就是補交（router 的 _supply，第 8 步）；
    # 補交是報修者的事，主管這時不能改；補交後回到填寫中，才能再送出分析
    supplying = record.case_state == "NEEDS_INFORMATION" and is_owner
    context.update({
        "claimed_now": claimed_now,
        "manual_form": record.draft.needs_manual_form(),
        "from_line": record.channel == "line",
        "data": data,
        "cards": _cards(data),
        "can_message": (editable or supplying) and is_owner,
        "can_edit": (editable and actor.role in EDIT_ROLES) or supplying,
        "can_submit": editable and is_owner,
        "supplying": supplying,
        "sites": dict(sorted(known.sites.items())),
        "assets": sorted(site_assets),
        "impact_definitions": IMPACT_DEFINITIONS,
        "impact_labels": IMPACT_LABELS,
        "page_config": {"case_id": record.case_id, "case_code": record.case_code, "reporter_id": record.reporter_id,
                        "fields": data["fields"]},
    })
    return templates.TemplateResponse(request, "intake/index.html", context)


METHODS = {
    "rule": "正式規則版（不用 AI）",
    "baseline": "固定順序 baseline（對照組）",
    "ai": "AI 方法（Gemma 4 離線比較）",
}


def _latest_ai_result() -> dict[str, Any] | None:
    """第 6 步的 AI 離線比較結果（evaluation/ 裡檔名有 _ai_ 的最新一份）；還沒跑就是 None。"""
    files = sorted(evaluate.OUTPUT_DIR.glob("*_ai_*.json")) if evaluate.OUTPUT_DIR.is_dir() else []
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


def _dataset_status() -> dict[str, Any]:
    """development＋validation 有幾筆、產生了幾筆對話、確認了幾筆。holdout 只算數量，不看內容。"""
    rows = read_jsonl(evaluate.CASES) if evaluate.CASES.is_file() else []
    status = {}
    for split in ("development", "validation", "selection_pool", "holdout"):
        items = [r for r in rows if r["split"] == split]
        status[split] = {"total": len(items),
                         "with_conversation": sum(bool(r["generation"].get("conversation")) for r in items),
                         "approved": sum(r["manual_review"]["status"] == "approved" for r in items)}
    return status


@pages.get("/demo/intake/evaluation", response_class=HTMLResponse, include_in_schema=False)
def evaluation_page(request: Request, method: str = "rule", include_unreviewed: bool = False):
    """
    評估頁（docs/01 第 8 節第 3 點）：只算 development、validation（holdout 等組長正式評分後才顯示）。
    預設只算已確認的資料；勾「包含未確認」只能開發時看，畫面會標明不能當成結果。
    """
    actor = web.page_actor(request)
    if actor is None:
        return web.role_required(request, actor, "任何 Demo 帳號")
    method = method if method in METHODS else "rule"
    cases = evaluate.load_cases(include_unreviewed=include_unreviewed)
    result = evaluate.evaluate(cases)
    context = {
        "method": method,
        "methods": METHODS,
        "include_unreviewed": include_unreviewed,
        "result": result,
        "ai_result": _latest_ai_result() if method == "ai" else None,
        "dataset": _dataset_status(),
        "field_labels": FIELD_LABELS,
        "baseline_questions": baseline.questions(),
    }
    return templates.TemplateResponse(request, "intake/evaluation.html", context)


# 模擬器裡的兩個 LINE 使用者（假的 userId，格式跟 LINE 一樣是 U 開頭 33 字）
SIMULATED_LINE_USERS = {
    "Usim00000000000000000000000000001": "模擬 LINE 使用者 1",
    "Usim00000000000000000000000000002": "模擬 LINE 使用者 2",
}


@pages.get("/demo/intake/line-simulator", response_class=HTMLResponse, include_in_schema=False)
def line_simulator_page(request: Request):
    """
    本機 LINE 模擬器頁（docs/01 第 8 節第 2 點）：送跟真實 LINE 一樣格式的事件到
    /api/v1/integrations/line-simulator/events，走跟真實 webhook 同一套處理（line.py）。
    可以模擬開始報修、查詢狀態、傳照片、重送同一個事件、格式錯誤的事件、LINE 斷線。
    第 8 步：列出這個模擬器收到的狀態通知（notify.py 放進 store.simulator_outbox，新的在上面），
    旁邊的「送出待送通知」按鈕呼叫通知發送 API（要主管或 Demo 管理登入）。
    """
    actor = web.page_actor(request)
    if actor is None:
        return web.role_required(request, actor, "任何 Demo 帳號")
    names = {line.user_tag(user_id): name for user_id, name in SIMULATED_LINE_USERS.items()}
    with store.memory_lock:
        outbox = list(store.simulator_outbox)
    notifications = [{**item, "to": names.get(item["user"], f"其他 LINE 使用者（代號 {item['user']}）"),
                      "at": web.taipei_time(item["at"])[:19]} for item in reversed(outbox)]
    return templates.TemplateResponse(request, "intake/line_simulator.html", {
        "page_config": {"users": SIMULATED_LINE_USERS, "start": line.START_COMMAND, "status": line.STATUS_COMMAND},
        "users": SIMULATED_LINE_USERS,
        "notifications": notifications,
        "can_dispatch": actor.role in DISPATCH_ROLES,
    })
