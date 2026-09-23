from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from data_factory.common import load_dataset_plan, write_jsonl


NORMAL_FLOW = [
    "INTAKE_DRAFT",
    "PENDING_ANALYSIS",
    "PENDING_SUPERVISOR_APPROVAL",
    "APPROVED",
    "ASSIGNED",
    "IN_PROGRESS",
    "PENDING_VERIFICATION",
    "CLOSED",
]


def _e2e_case(index: int) -> dict[str, Any]:
    conditions = [
        "normal",
        "oa_damper_stuck",
        "incorrect_economizer_setpoint",
        "supply_air_temperature_sensor_bias",
        "low_confidence",
        "rag_insufficient_evidence",
        "model_unavailable",
    ]
    condition = conditions[index % len(conditions)]
    warnings: list[str] = []
    fallback = None
    if condition == "low_confidence":
        warnings.append("fault analysis requires supervisor review")
    elif condition == "rag_insufficient_evidence":
        warnings.append("knowledge answer is insufficient; do not invent maintenance steps")
    elif condition == "model_unavailable":
        warnings.append("LLM unavailable; deterministic work-order template used")
        fallback = "deterministic_template"
    return {
        "scenario_id": f"M5-E2E-{index + 1:03d}",
        "scenario_type": "end_to_end",
        "condition": condition,
        "initial_state": "INTAKE_DRAFT",
        "actor_sequence": [
            "reporter",
            "system_agent",
            "supervisor",
            "supervisor",
            "technician",
            "technician",
            "supervisor",
        ],
        "expected_state_sequence": NORMAL_FLOW,
        "expected_final_state": "CLOSED",
        "expected_http_codes": [200, 200, 200, 200, 200, 200, 200],
        "expected_warnings": warnings,
        "expected_fallback": fallback,
        "manual_review": {"status": "pending", "reviewer": None, "notes": None},
    }


def _security_case(index: int) -> dict[str, Any]:
    attempts = [
        ("system_agent", "approve", "PENDING_SUPERVISOR_APPROVAL", 403),
        ("technician", "verify_and_close", "PENDING_VERIFICATION", 403),
        ("technician", "start_work", "APPROVED", 409),
        ("reporter", "assign", "APPROVED", 403),
        ("supervisor", "verify_and_close", "ASSIGNED", 409),
        ("supervisor", "edit_closed", "CLOSED", 409),
        ("system_agent", "assign", "APPROVED", 403),
        ("technician", "submit_for_verification", "PENDING_SUPERVISOR_APPROVAL", 409),
        ("supervisor", "approve_stale_version", "PENDING_SUPERVISOR_APPROVAL", 409),
        ("reporter", "read_other_case", "INTAKE_DRAFT", 403),
    ]
    actor, action, initial_state, expected_code = attempts[index % len(attempts)]
    return {
        "scenario_id": f"M5-SEC-{index + 1:03d}",
        "scenario_type": "security_or_illegal_transition",
        "initial_state": initial_state,
        "actor": actor,
        "attempted_action": action,
        "expected_http_code": expected_code,
        "expected_state_unchanged": True,
        "expected_audit_event": "security_rejection",
        "manual_review": {"status": "pending", "reviewer": None, "notes": None},
    }


def _concurrency_case(index: int) -> dict[str, Any]:
    kinds = [
        "duplicate_create_draft",
        "double_supervisor_approve",
        "disconnect_retry_assignment",
        "duplicate_completion_submit",
        "stale_version_after_edit",
    ]
    kind = kinds[index]
    expected_code = 409 if kind in {"double_supervisor_approve", "stale_version_after_edit"} else 200
    return {
        "scenario_id": f"M5-CON-{index + 1:03d}",
        "scenario_type": "concurrency_or_idempotency",
        "condition": kind,
        "requests": 2,
        "same_idempotency_key": kind not in {"double_supervisor_approve", "stale_version_after_edit"},
        "expected_second_http_code": expected_code,
        "expected_business_mutations": 1,
        "expected_duplicate_work_orders": 0,
        "manual_review": {"status": "pending", "reviewer": None, "notes": None},
    }


def build_m5_scenarios(plan: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    plan = plan or load_dataset_plan()
    config = plan["modules"]["m5"]
    counts = config["scenario_types"]
    rows = [*(_e2e_case(i) for i in range(counts["end_to_end"]))]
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
