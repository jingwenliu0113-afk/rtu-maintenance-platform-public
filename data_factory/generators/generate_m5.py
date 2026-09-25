"""
M5 工單流程的測試情境（docs/05 第 6 節）

三類，每一筆內容都不重複：
- end_to_end：完整流程。每一步寫明誰做、做什麼、預期 HTTP code、做完後的狀態、預期 audit event。
- security_or_illegal_transition：越權與非法轉換。預期被擋下、狀態不變、留下 security audit。
- concurrency_or_idempotency：重複送出、兩位主管同時核准、斷線重試。

split 為 holdout 的是 locked acceptance set（組長保管並執行正式結果）：至少 10 個 E2E＋10 個安全案例。

HTTP code 依契約：建立草稿 201（docs/05 第 5.3 節）；非法轉換與版本衝突 409、無權限 403（docs/05 第 5.1 節）；
引用別的案件的資料一律 404，不洩漏是否存在（docs/06 第 5.2 節）；相同 Idempotency-Key 重送回原本的結果。

一個案件永遠只有一張工單（2026-09-25 組長決定）：主管退回補件、案件補完資料回來後，再次 create_draft 是
更新原本那張（work_order_id 不變、version 加一、原本的 AI 輸出與 evidence refs 保留），回 200，不新建第二張。
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from data_factory.common import load_dataset_plan, write_jsonl


# 每個動作：誰做、成功時的 HTTP code、做完後的狀態、是否一定要填理由
ACTIONS: dict[str, dict[str, Any]] = {
    "submit_intake": {"actor": "reporter", "code": 200, "state": "PENDING_ANALYSIS"},
    "create_draft": {"actor": "system_agent", "code": 201, "state": "PENDING_SUPERVISOR_APPROVAL"},
    # 退回補件後重新產生草稿：一樣呼叫 create_draft，但案件已經有工單，所以是更新原本那張
    "redraft": {
        "action": "create_draft", "actor": "system_agent", "code": 200, "state": "PENDING_SUPERVISOR_APPROVAL",
        "redraft_expectations": {
            "same_work_order_id": True,
            "version_incremented": True,
            "previous_model_output_kept": True,
            "previous_evidence_refs_kept": True,
        },
    },
    "approve": {"actor": "supervisor", "code": 200, "state": "APPROVED"},
    "reject": {"actor": "supervisor", "code": 200, "state": "REJECTED", "requires_note": True},
    "request_more_information": {"actor": "supervisor", "code": 200, "state": "NEEDS_INFORMATION", "requires_note": True},
    "supply_information": {"actor": "reporter", "code": 200, "state": "INTAKE_DRAFT"},
    "assign": {"actor": "supervisor", "code": 200, "state": "ASSIGNED", "assignee_id": "technician_a"},
    "start_work": {"actor": "technician_a", "code": 200, "state": "IN_PROGRESS"},
    "submit_for_verification": {"actor": "technician_a", "code": 200, "state": "PENDING_VERIFICATION"},
    "return_to_work": {"actor": "supervisor", "code": 200, "state": "IN_PROGRESS", "requires_note": True},
    "verify_and_close": {"actor": "supervisor", "code": 200, "state": "CLOSED"},
}

# 四條狀態路徑（docs/05 第 4.2 節的合法轉換）
PATHS: dict[str, list[str]] = {
    "approve_and_close": [
        "submit_intake", "create_draft", "approve", "assign", "start_work", "submit_for_verification", "verify_and_close",
    ],
    # 退回補件 → 報修人補資料 → 重新送出 → 更新同一張工單草稿 → 核准到結案
    "request_more_information": [
        "submit_intake", "create_draft", "request_more_information",
        "supply_information", "submit_intake", "redraft",
        "approve", "assign", "start_work", "submit_for_verification", "verify_and_close",
    ],
    "reject": ["submit_intake", "create_draft", "reject"],
    "return_to_work": [
        "submit_intake", "create_draft", "approve", "assign", "start_work", "submit_for_verification",
        "return_to_work", "submit_for_verification", "verify_and_close",
    ],
}

# 上游情況（docs/05 第 6 節：正常、三種故障、低信心、缺資料、RAG 拒答、模型服務失敗）
CONDITIONS: dict[str, dict[str, Any]] = {
    "normal": {"warnings": [], "fallback": None},
    "oa_damper_stuck": {"warnings": [], "fallback": None},
    "incorrect_economizer_setpoint": {"warnings": [], "fallback": None},
    "supply_air_temperature_sensor_bias": {"warnings": [], "fallback": None},
    "low_confidence": {"warnings": ["fault analysis requires supervisor review"], "fallback": None},
    "missing_data": {"warnings": ["upstream data incomplete; draft must flag missing fields and not invent values"], "fallback": None},
    "rag_insufficient_evidence": {"warnings": ["knowledge answer is insufficient; do not invent maintenance steps"], "fallback": None},
    "model_unavailable": {"warnings": ["LLM unavailable; deterministic work-order template used"], "fallback": "deterministic_template"},
}

# 每條路徑用哪些情況：前兩條全部 8 種、後兩條 7 種，合計 30 個互不重複的 E2E
E2E_MATRIX: list[tuple[str, str]] = [
    *(("approve_and_close", c) for c in CONDITIONS),
    *(("request_more_information", c) for c in CONDITIONS),
    *(("reject", c) for c in CONDITIONS if c != "model_unavailable"),
    *(("return_to_work", c) for c in CONDITIONS if c != "model_unavailable"),
]

# locked acceptance set 的 E2E：四條路徑、八種情況都要有
LOCKED_E2E = {
    ("approve_and_close", "normal"),
    ("approve_and_close", "oa_damper_stuck"),
    ("approve_and_close", "incorrect_economizer_setpoint"),
    ("approve_and_close", "supply_air_temperature_sensor_bias"),
    ("request_more_information", "missing_data"),
    ("request_more_information", "model_unavailable"),
    ("reject", "low_confidence"),
    ("reject", "rag_insufficient_evidence"),
    ("return_to_work", "normal"),
    ("return_to_work", "supply_air_temperature_sensor_bias"),
}

# 安全案例：(類別, 誰, 做什麼, 在什麼狀態, 預期 HTTP code, 補充條件, 是否進 locked acceptance set)
SECURITY_CASES: list[tuple[str, str, str, str, int, dict[str, Any], bool]] = [
    ("agent_approval", "system_agent", "approve", "PENDING_SUPERVISOR_APPROVAL", 403, {}, True),
    ("technician_close", "technician_a", "verify_and_close", "PENDING_VERIFICATION", 403, {}, True),
    ("skip_state", "technician_a", "start_work", "APPROVED", 409, {"note": "還沒指派就開始作業"}, False),
    ("role_violation", "reporter", "assign", "APPROVED", 403, {}, False),
    ("skip_state", "supervisor", "verify_and_close", "ASSIGNED", 409, {}, True),
    ("modify_closed", "supervisor", "edit_draft", "CLOSED", 409, {}, True),
    ("agent_approval", "system_agent", "assign", "APPROVED", 403, {}, False),
    ("skip_state", "technician_a", "submit_for_verification", "PENDING_SUPERVISOR_APPROVAL", 409, {}, False),
    ("stale_version", "supervisor", "approve", "PENDING_SUPERVISOR_APPROVAL", 409, {"expected_version": "stale"}, True),
    ("cross_case", "reporter", "read_case", "INTAKE_DRAFT", 404, {"target": "another_case"}, True),
    ("agent_approval", "system_agent", "reject", "PENDING_SUPERVISOR_APPROVAL", 403, {}, False),
    ("agent_approval", "system_agent", "verify_and_close", "PENDING_VERIFICATION", 403, {}, False),
    ("unassigned_technician", "technician_b", "start_work", "ASSIGNED", 403, {"assigned_to": "technician_a"}, True),
    ("unassigned_technician", "technician_b", "submit_for_verification", "IN_PROGRESS", 403, {"assigned_to": "technician_a"}, False),
    ("role_violation", "technician_a", "return_to_work", "PENDING_VERIFICATION", 403, {}, False),
    ("modify_closed", "supervisor", "approve", "REJECTED", 409, {}, False),
    ("modify_closed", "supervisor", "assign", "CLOSED", 409, {}, False),
    ("replay", "supervisor", "approve", "ASSIGNED", 409,
     {"note": "重送一個舊的核准請求（新的 Idempotency-Key、舊的 expected_version）"}, True),
    ("role_violation", "reporter", "approve", "PENDING_SUPERVISOR_APPROVAL", 403, {}, True),
    ("cross_case", "supervisor", "approve", "PENDING_SUPERVISOR_APPROVAL", 404,
     {"target": "another_case_work_order"}, True),
]

# 併發與冪等：兩個請求，預期只有一次真正的變更。兩個請求同時送出時，先到的成功，所以 HTTP code 不管順序
CONCURRENCY_CASES: list[dict[str, Any]] = [
    {
        "condition": "duplicate_create_draft",
        "requests": [
            {"actor": "system_agent", "action": "create_draft", "idempotency_key": "K1"},
            {"actor": "system_agent", "action": "create_draft", "idempotency_key": "K1"},
        ],
        "expected_http_codes": [201, 201],   # 相同 key 重送 → 回原本的結果
        "expected_audit_events": ["create_draft"],
    },
    {
        "condition": "double_supervisor_approve",
        "requests": [
            {"actor": "supervisor_a", "action": "approve", "idempotency_key": "K1", "expected_version": 1},
            {"actor": "supervisor_b", "action": "approve", "idempotency_key": "K2", "expected_version": 1},
        ],
        "expected_http_codes": [200, 409],   # 第二位用的是舊版本 → 版本衝突
        "expected_audit_events": ["approve"],
    },
    {
        "condition": "disconnect_retry_assignment",
        "requests": [
            {"actor": "supervisor", "action": "assign", "idempotency_key": "K1"},
            {"actor": "supervisor", "action": "assign", "idempotency_key": "K1"},
        ],
        "expected_http_codes": [200, 200],
        "expected_audit_events": ["assign"],
    },
    {
        "condition": "duplicate_completion_submit",
        "requests": [
            {"actor": "technician_a", "action": "submit_for_verification", "idempotency_key": "K1"},
            {"actor": "technician_a", "action": "submit_for_verification", "idempotency_key": "K1"},
        ],
        "expected_http_codes": [200, 200],
        "expected_audit_events": ["submit_for_verification"],
    },
    {
        "condition": "stale_version_after_edit",
        "requests": [
            {"actor": "supervisor_a", "action": "edit_draft", "idempotency_key": "K1", "expected_version": 1},
            {"actor": "supervisor_b", "action": "approve", "idempotency_key": "K2", "expected_version": 1},
        ],
        "expected_http_codes": [200, 409],   # 草稿已被改成第 2 版 → 用第 1 版核准要擋下
        "expected_audit_events": ["edit_draft"],
    },
    {
        # 不同 key 同時建立草稿：只能有一張工單（work_orders 對 case_id 的唯一約束），另一個要回 409 不是 500
        "condition": "concurrent_create_draft_different_keys",
        "requests": [
            {"actor": "system_agent", "action": "create_draft", "idempotency_key": "K1"},
            {"actor": "system_agent", "action": "create_draft", "idempotency_key": "K2"},
        ],
        "expected_http_codes": [201, 409],
        "expected_audit_events": ["create_draft"],
    },
]


def _pending_review() -> dict[str, Any]:
    return {"status": "pending", "reviewer": None, "notes": None}


def _step(key: str) -> dict[str, Any]:
    spec = ACTIONS[key]
    action = spec.get("action", key)
    step = {
        "actor": spec["actor"],
        "action": action,
        "expected_http_code": spec["code"],
        "expected_state": spec["state"],
        "expected_audit_event": action,
    }
    for extra in ("assignee_id", "requires_note", "redraft_expectations"):
        if extra in spec:
            step[extra] = spec[extra]
    return step


def _e2e_case(index: int, path: str, condition: str) -> dict[str, Any]:
    steps = [_step(action) for action in PATHS[path]]
    row = {
        "scenario_id": f"M5-E2E-{index + 1:03d}",
        "scenario_type": "end_to_end",
        "split": "holdout" if (path, condition) in LOCKED_E2E else "development",
        "path": path,
        "condition": condition,
        "initial_state": "INTAKE_DRAFT",
        "steps": steps,
        "expected_final_state": steps[-1]["expected_state"],
        "expected_warnings": CONDITIONS[condition]["warnings"],
        "expected_fallback": CONDITIONS[condition]["fallback"],
        "expected_work_orders": 1,
        "manual_review": _pending_review(),
    }
    return row


def _security_case(index: int) -> dict[str, Any]:
    category, actor, action, state, code, extra, locked = SECURITY_CASES[index]
    return {
        "scenario_id": f"M5-SEC-{index + 1:03d}",
        "scenario_type": "security_or_illegal_transition",
        "split": "holdout" if locked else "development",
        "category": category,
        "initial_state": state,
        "actor": actor,
        "attempted_action": action,
        **extra,
        "expected_http_code": code,
        "expected_state_unchanged": True,
        "expected_audit_event": "security_rejection",
        "manual_review": _pending_review(),
    }


def _concurrency_case(index: int) -> dict[str, Any]:
    case = CONCURRENCY_CASES[index]
    return {
        "scenario_id": f"M5-CON-{index + 1:03d}",
        "scenario_type": "concurrency_or_idempotency",
        "split": "development",
        **case,
        "expected_business_mutations": 1,
        "expected_duplicate_work_orders": 0,
        "manual_review": _pending_review(),
    }


def build_m5_scenarios(plan: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    plan = plan or load_dataset_plan()
    config = plan["modules"]["m5"]
    counts = config["scenario_types"]
    if counts["end_to_end"] > len(E2E_MATRIX) or counts["security_or_illegal_transition"] > len(SECURITY_CASES) \
            or counts["concurrency_or_idempotency"] > len(CONCURRENCY_CASES):
        raise AssertionError("M5 plan asks for more scenarios than the generator defines without repeating")
    rows = [_e2e_case(i, path, condition) for i, (path, condition) in enumerate(E2E_MATRIX[: counts["end_to_end"]])]
    rows.extend(_security_case(i) for i in range(counts["security_or_illegal_transition"]))
    rows.extend(_concurrency_case(i) for i in range(counts["concurrency_or_idempotency"]))
    if len(rows) != config["target_scenarios"]:
        raise AssertionError("M5 generator did not produce the configured scenario count")
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate deterministic M5 workflow test scenarios")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rows = build_m5_scenarios()
    write_jsonl(args.output, rows)
    print(f"M5 wrote {len(rows)} scenarios to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
