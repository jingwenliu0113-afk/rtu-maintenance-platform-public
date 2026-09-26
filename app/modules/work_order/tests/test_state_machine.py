"""
M5 工單流程｜第 2 步測試：狀態機與角色權限（docs/05 第 4 節）

把「狀態 × 動作 × 角色」的組合全部試一遍（10 × 10 × 6 = 600 種），確認：
- 角色不對 → 403
- 角色對，但現在的狀態不能做這個動作 → 409
- 只有契約第 4.2 節表上的組合會通過，而且會走到正確的下一個狀態
另外確認：技師只能動指派給自己的工單；AI（system_agent）只能建立草稿。
M1 的 3 個轉移（docs/06 第 4 節；M1 透過共用的 app/common/case_state.py 呼叫）另外試一遍：只有報修者本人可以做。

下面的 CONTRACT 是照契約另外寫的一份，不是從程式抄過來的；兩邊對不上，測試就會失敗。

在本機執行（在 rtu-maintenance-platform 資料夾裡）：
    pytest app/modules/work_order -q
"""

from typing import get_args

import pytest

from app.common.auth import DEMO_ACCOUNTS, SYSTEM_AGENT
from app.common.errors import ApiError
from app.common.schemas import CaseState
from app.modules.work_order.state_machine import INTAKE_ACTIONS, RULES, check_action

STATES = get_args(CaseState)

# 契約第 4.2 節的表：動作 → (現在必須是哪個狀態, 做完變成哪個狀態, 哪些角色可以做)
# edit_draft 是主管修改草稿（第 5.4 節），做完狀態不變。
CONTRACT = {
    "create_draft": ("PENDING_ANALYSIS", "PENDING_SUPERVISOR_APPROVAL", {"system_agent", "supervisor"}),
    "edit_draft": ("PENDING_SUPERVISOR_APPROVAL", "PENDING_SUPERVISOR_APPROVAL", {"supervisor"}),
    "request_more_information": ("PENDING_SUPERVISOR_APPROVAL", "NEEDS_INFORMATION", {"supervisor"}),
    "approve": ("PENDING_SUPERVISOR_APPROVAL", "APPROVED", {"supervisor"}),
    "reject": ("PENDING_SUPERVISOR_APPROVAL", "REJECTED", {"supervisor"}),
    "assign": ("APPROVED", "ASSIGNED", {"supervisor"}),
    "start_work": ("ASSIGNED", "IN_PROGRESS", {"technician"}),
    "submit_for_verification": ("IN_PROGRESS", "PENDING_VERIFICATION", {"technician"}),
    "verify_and_close": ("PENDING_VERIFICATION", "CLOSED", {"supervisor"}),
    "return_to_work": ("PENDING_VERIFICATION", "IN_PROGRESS", {"supervisor"}),
}

# 每種角色派一個代表。技師用 technician_a，並且假設工單就是指派給他。
ACTORS = {
    "reporter": DEMO_ACCOUNTS["reporter_a"],
    "supervisor": DEMO_ACCOUNTS["supervisor_a"],
    "technician": DEMO_ACCOUNTS["technician_a"],
    "auditor": DEMO_ACCOUNTS["auditor"],
    "admin": DEMO_ACCOUNTS["admin"],
    "system_agent": SYSTEM_AGENT,
}


def outcome(state, action, actor, assignee_id="technician_a"):
    """通過就回下一個狀態；被擋下就回 HTTP 狀態碼（403／409）。"""
    try:
        return check_action(state, action, actor, assignee_id=assignee_id)
    except ApiError as error:
        return error.status_code


def expected_outcome(state, action, role):
    required_state, next_state, allowed_roles = CONTRACT[action]
    if role not in allowed_roles:
        return 403
    if state != required_state:
        return 409
    return next_state


def test_every_state_action_role_combination():
    """600 種組合一個一個試；對不上的全部列出來。"""
    combinations = [(state, action, role) for state in STATES for action in CONTRACT for role in ACTORS]
    assert len(combinations) == 600

    wrong = []
    for state, action, role in combinations:
        expected = expected_outcome(state, action, role)
        actual = outcome(state, action, ACTORS[role])
        if actual != expected:
            wrong.append(f"{state} ＋ {action} ＋ {role}：應該是 {expected}，實際是 {actual}")
    assert not wrong, f"有 {len(wrong)} 種組合不對：\n" + "\n".join(wrong)


def test_only_contract_combinations_pass():
    """600 種裡面，只有契約表上的 11 種會通過（create_draft 有兩種角色可以做）。"""
    passed = [
        (state, action, role)
        for state in STATES for action in CONTRACT for role in ACTORS
        if not isinstance(outcome(state, action, ACTORS[role]), int)
    ]
    assert len(passed) == 11, passed


def test_system_agent_can_only_create_drafts():
    """AI（system_agent）除了建立草稿，其他動作在任何狀態都是 403（docs/05 第 1、4.2 節）。"""
    for action, (required_state, _, _) in CONTRACT.items():
        result = outcome(required_state, action, SYSTEM_AGENT)
        if action == "create_draft":
            assert result == "PENDING_SUPERVISOR_APPROVAL"
        else:
            assert result == 403, f"AI 不可以 {action}"


def test_technician_can_only_touch_own_work_order():
    """技師 B 不能動指派給技師 A 的工單，回 403。"""
    assert outcome("ASSIGNED", "start_work", DEMO_ACCOUNTS["technician_b"], assignee_id="technician_a") == 403
    assert outcome("IN_PROGRESS", "submit_for_verification", DEMO_ACCOUNTS["technician_b"], assignee_id="technician_a") == 403
    # 還沒指派給任何人的工單，也不能開始作業
    assert outcome("ASSIGNED", "start_work", DEMO_ACCOUNTS["technician_a"], assignee_id=None) == 403


# ---------- M1 的 3 個轉移（docs/06 第 4 節） ----------

# 照 docs/06 第 4 節另外寫的一份：只有報修者本人可以做
M1_CONTRACT = {
    "submit_intake": ("INTAKE_DRAFT", "PENDING_ANALYSIS", {"reporter"}),
    "mark_information_missing": ("INTAKE_DRAFT", "NEEDS_INFORMATION", {"reporter"}),
    "supply_information": ("NEEDS_INFORMATION", "INTAKE_DRAFT", {"reporter"}),
}


def m1_outcome(state, action, actor, reporter_id="reporter_a"):
    """M1 的動作（案件是報修者 A 的）：通過就回下一個狀態；被擋下就回 HTTP 狀態碼（403／404／409）。"""
    try:
        return check_action(state, action, actor, reporter_id=reporter_id)
    except ApiError as error:
        return error.status_code


def test_m1_transitions_every_combination():
    """M1 的 3 個動作 × 10 種狀態 × 6 種角色 = 180 種組合；角色不對 403、狀態不對 409。"""
    wrong = []
    for state in STATES:
        for action, (required_state, next_state, allowed_roles) in M1_CONTRACT.items():
            for role, actor in ACTORS.items():
                expected = 403 if role not in allowed_roles else 409 if state != required_state else next_state
                actual = m1_outcome(state, action, actor)
                if actual != expected:
                    wrong.append(f"{state} ＋ {action} ＋ {role}：應該是 {expected}，實際是 {actual}")
    assert not wrong, f"有 {len(wrong)} 種組合不對：\n" + "\n".join(wrong)


def test_reporter_can_only_touch_own_case():
    """
    報修者 B 動報修者 A 的案件：回 404，跟找不到案件一模一樣（docs/06 第 3、5.2 節）。
    狀態不對也是 404，不是 409：不透露別人的案件現在是什麼狀態。
    """
    reporter_b = DEMO_ACCOUNTS["reporter_b"]
    for action, (required_state, _, _) in M1_CONTRACT.items():
        for state in (required_state, "CLOSED"):
            with pytest.raises(ApiError) as caught:
                check_action(state, action, reporter_b, reporter_id="reporter_a")
            assert (caught.value.status_code, caught.value.code) == (404, "CASE_NOT_FOUND"), (action, state)
    # 沒有報修者的案件，哪個報修者都不能動
    assert m1_outcome("INTAKE_DRAFT", "submit_intake", DEMO_ACCOUNTS["reporter_a"], reporter_id=None) == 404


def test_state_machine_has_exactly_the_contract_actions():
    """狀態機只有契約上的動作：M5 的 10 個（docs/05 第 4.2 節）＋ M1 的 3 個（docs/06 第 4 節），沒有別的。"""
    assert set(RULES) == set(CONTRACT) | set(M1_CONTRACT)
    assert INTAKE_ACTIONS == set(M1_CONTRACT)
