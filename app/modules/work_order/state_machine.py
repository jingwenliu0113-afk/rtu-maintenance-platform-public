"""
M5 工單流程 — 狀態機與角色權限（docs/05 第 4 節）

這裡只放「規則」：現在的狀態、要做的動作、誰在做 → 可以就回傳下一個狀態，不行就擋下來。
不存資料、不寫紀錄；存資料和寫稽核紀錄在 store.py。

檢查順序（跟 M5 的測試情境一致）：
1. 角色不對 → 403（例如 AI 想核准、技師想結案）
2. 角色對，但現在的狀態不能做這個動作 → 409（例如還沒指派就開始作業）
3. 技師動的不是指派給自己的工單 → 403
"""

from typing import Literal

from app.common.auth import Actor
from app.common.errors import ApiError
from app.common.schemas import CaseState

MODULE = "work_order_decision"

# actions 網址可以做的 8 個動作（docs/05 第 4.2 節）。
# 另外兩個：create_draft 走 work-order-drafts 網址，edit_draft（主管修改草稿）走 PATCH draft 網址。
Action = Literal[
    "request_more_information",
    "approve",
    "reject",
    "assign",
    "start_work",
    "submit_for_verification",
    "verify_and_close",
    "return_to_work",
]

# docs/05 第 4.2 節的表：動作 → (現在必須是哪個狀態, 做完變成哪個狀態, 哪些角色可以做)
RULES: dict[str, tuple[CaseState, CaseState, frozenset[str]]] = {
    "create_draft": ("PENDING_ANALYSIS", "PENDING_SUPERVISOR_APPROVAL", frozenset({"system_agent", "supervisor"})),
    "edit_draft": ("PENDING_SUPERVISOR_APPROVAL", "PENDING_SUPERVISOR_APPROVAL", frozenset({"supervisor"})),
    "request_more_information": ("PENDING_SUPERVISOR_APPROVAL", "NEEDS_INFORMATION", frozenset({"supervisor"})),
    "approve": ("PENDING_SUPERVISOR_APPROVAL", "APPROVED", frozenset({"supervisor"})),
    "reject": ("PENDING_SUPERVISOR_APPROVAL", "REJECTED", frozenset({"supervisor"})),
    "assign": ("APPROVED", "ASSIGNED", frozenset({"supervisor"})),
    "start_work": ("ASSIGNED", "IN_PROGRESS", frozenset({"technician"})),
    "submit_for_verification": ("IN_PROGRESS", "PENDING_VERIFICATION", frozenset({"technician"})),
    "verify_and_close": ("PENDING_VERIFICATION", "CLOSED", frozenset({"supervisor"})),
    "return_to_work": ("PENDING_VERIFICATION", "IN_PROGRESS", frozenset({"supervisor"})),
}

# 只有「被指派的那位技師」可以做的動作
ASSIGNEE_ONLY = frozenset({"start_work", "submit_for_verification"})


def check_action(state: CaseState, action: str, actor: Actor, assignee_id: str | None = None) -> CaseState:
    """檢查這個人現在能不能做這個動作。可以 → 回傳下一個狀態；不行 → raise ApiError（403／409）。"""
    required_state, next_state, allowed_roles = RULES[action]
    if actor.role not in allowed_roles:
        raise ApiError(403, "FORBIDDEN", "這個角色不能執行這個動作", module=MODULE,
                       details={"action": action, "role": actor.role})
    if state != required_state:
        raise ApiError(409, "INVALID_TRANSITION", "目前的狀態不能執行這個動作", module=MODULE,
                       details={"action": action, "case_state": state})
    if action in ASSIGNEE_ONLY and actor.actor_id != assignee_id:
        raise ApiError(403, "NOT_ASSIGNED", "這張工單不是指派給你的", module=MODULE,
                       details={"action": action})
    return next_state
