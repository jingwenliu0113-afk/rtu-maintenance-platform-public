from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from data_factory.common import (
    DATA_FACTORY_ROOT,
    load_dataset_plan,
    read_json,
    read_jsonl,
    write_json,
)

# M1 每筆資料的來源標記。2026-09-24 組長決定：鎖定測試（holdout）可以是
# AI 草稿經 owner 逐筆核對，不強制人工重寫；若有人手寫或大幅改寫，改標後兩者。
M1_ALLOWED_PROVENANCE = {
    "ai_draft_requires_full_review",
    "reviewer_authored",
    "reviewer_substantially_rewritten",
}


def _load_jsonl(
    path: Path,
    errors: list[str],
    label: str,
) -> list[dict[str, Any]]:
    if not path.is_file():
        errors.append(f"{label}: missing {path.name}")
        return []
    try:
        return read_jsonl(path)
    except (OSError, json.JSONDecodeError, TypeError) as exc:
        errors.append(f"{label}: cannot read {path.name}: {exc}")
        return []


def _expect_counts(
    actual: Counter[str],
    expected: dict[str, int],
    errors: list[str],
    label: str,
) -> None:
    normalized = dict(sorted((str(key), value) for key, value in actual.items()))
    wanted = dict(sorted((str(key), value) for key, value in expected.items()))
    if normalized != wanted:
        errors.append(f"{label}: expected {wanted}, got {normalized}")


def _expect_unique(rows: list[dict[str, Any]], key: str, errors: list[str], label: str) -> None:
    values = [row.get(key) for row in rows]
    if any(not isinstance(value, str) or not value for value in values):
        errors.append(f"{label}: every row must have {key}")
    comparable = [value for value in values if isinstance(value, str)]
    if len(set(comparable)) != len(comparable):
        errors.append(f"{label}: duplicate {key}")


def _validate_m1(
    release_dir: Path,
    plan: dict[str, Any],
    ready_mode: bool,
    errors: list[str],
    warnings: list[str],
) -> dict[str, Any]:
    rows = _load_jsonl(release_dir / "m1" / "cases.jsonl", errors, "M1")
    config = plan["modules"]["m1"]
    if len(rows) != config["target_conversations"]:
        errors.append(f"M1: expected {config['target_conversations']} rows, got {len(rows)}")
    _expect_unique(rows, "evaluation_case_id", errors, "M1")
    _expect_unique(rows, "scenario_group_id", errors, "M1")
    _expect_counts(Counter(row.get("split") for row in rows), config["splits"], errors, "M1 splits")

    approved = 0
    conversations = 0
    for row in rows:
        generation = row.get("generation", {})
        review = row.get("manual_review", {})
        if generation.get("conversation"):
            conversations += 1
        if review.get("status") == "approved":
            approved += 1
        if ready_mode:
            if not generation.get("conversation"):
                errors.append(f"M1: {row.get('evaluation_case_id')} has no generated/reviewed conversation")
            if review.get("status") != "approved" or not review.get("reviewer"):
                errors.append(f"M1: {row.get('evaluation_case_id')} lacks reviewer approval")
            if review.get("provenance") not in M1_ALLOWED_PROVENANCE:
                errors.append(
                    f"M1: {row.get('evaluation_case_id')} has unrecognised provenance "
                    f"{review.get('provenance')!r}"
                )
    if not ready_mode and approved < len(rows):
        warnings.append(f"M1: {len(rows) - approved} rows still require human approval")
    return {"rows": len(rows), "with_conversation": conversations, "approved": approved}


def _validate_m2(
    release_dir: Path,
    plan: dict[str, Any],
    ready_mode: bool,
    errors: list[str],
    warnings: list[str],
) -> dict[str, Any]:
    module_dir = release_dir / "m2"
    rows = _load_jsonl(module_dir / "labels.jsonl", errors, "M2")
    config = plan["modules"]["m2"]
    if len(rows) != config["target_core_images"]:
        errors.append(f"M2: expected {config['target_core_images']} rows, got {len(rows)}")
    _expect_unique(rows, "image_id", errors, "M2")
    _expect_unique(rows, "source_scene_id", errors, "M2")
    _expect_counts(Counter(row.get("kind") for row in rows), config["core_images"], errors, "M2 kinds")
    _expect_counts(Counter(row.get("split") for row in rows), config["splits"], errors, "M2 splits")

    approved = 0
    pending_capture = 0
    whitelist = set(config.get("quality_issues_whitelist", []))
    images_by_digest: dict[str, list[str]] = {}
    for row in rows:
        row_id = row.get("image_id")
        # quality_issues 只能用 docs/02 第 4.2 節的白名單值
        unknown_issues = set(row.get("quality_issues") or []) - whitelist
        if unknown_issues:
            errors.append(f"M2: {row_id} uses quality_issues outside the whitelist: {sorted(unknown_issues)}")
        # readings 照 docs/02 第 4.2 節：每筆要有 name、value、unit
        for reading in row.get("ground_truth", {}).get("readings", []):
            if not all(key in reading for key in ("name", "value", "unit")):
                errors.append(f"M2: {row_id} has a reading without name/value/unit: {reading}")
        status = row.get("file_status")
        file_path = row.get("file_path")
        if not isinstance(file_path, str) or not file_path:
            errors.append(f"M2: {row_id} has no file_path")
            continue
        local_file = module_dir / file_path
        if status == "pending_capture":
            pending_capture += 1
            target = row.get("capture_target_path")
            if not isinstance(target, str) or not (module_dir / target).is_file():
                errors.append(f"M2: {row_id} capture target is missing")
            if ready_mode:
                errors.append(f"M2: {row_id} phone recapture is still pending")
        elif status == "ready":
            if not local_file.is_file():
                errors.append(f"M2: {row_id} points to a missing image")
            else:
                digest = hashlib.sha256(local_file.read_bytes()).hexdigest()
                images_by_digest.setdefault(digest, []).append(f"{row_id} ({row.get('split')})")
        else:
            errors.append(f"M2: {row_id} has invalid file_status {status!r}")

        review = row.get("manual_review", {})
        if review.get("status") == "approved":
            approved += 1
        elif ready_mode:
            errors.append(f"M2: {row_id} lacks manual approval")
    # 防資料洩漏（docs/02 第 6.2 節）：鎖定測試的畫面配置與警報內容，不可出現在開發／驗證
    def _seen(split_is_holdout: bool, pick) -> set:
        return {value for row in rows if (row.get("split") == "holdout") == split_is_holdout
                for value in [pick(row)] if value}
    for label, pick in (
        ("screen template", lambda row: row.get("screen_template_id")),
        ("alarm code", lambda row: row.get("ground_truth", {}).get("alarm_code")),
    ):
        leaked = _seen(True, pick) & _seen(False, pick)
        if leaked:
            errors.append(f"M2: holdout reuses {label}s seen in development/validation: {sorted(leaked)}")
    # 同一張圖不能重複算進 120 張、也不能放在不同組（docs/02 第 6.2 節）：正式放行時擋下，草稿時先提醒
    repeated = [" = ".join(images) for images in images_by_digest.values() if len(images) > 1]
    if repeated:
        (errors if ready_mode else warnings).append(f"M2: same image used more than once: {'; '.join(repeated)}")
    if not ready_mode and pending_capture:
        warnings.append(f"M2: {pending_capture} phone recaptures remain")
    if not ready_mode and approved < len(rows):
        warnings.append(f"M2: {len(rows) - approved} core images still require human approval")
    return {"rows": len(rows), "pending_capture": pending_capture, "approved": approved}


def _validate_m3(
    release_dir: Path,
    plan: dict[str, Any],
    ready_mode: bool,
    errors: list[str],
    warnings: list[str],
) -> dict[str, Any]:
    module_dir = release_dir / "m3"
    required = set(plan["modules"]["m3"]["required_labels"])
    request_path = module_dir / "source_request.json"
    if not request_path.is_file():
        errors.append("M3: missing source_request.json")

    inspection_path = module_dir / "inspection.json"
    manifest_path = module_dir / "data_manifest.jsonl"
    if not inspection_path.is_file() or not manifest_path.is_file():
        if ready_mode:
            errors.append("M3: archive has not been inspected and extracted")
        else:
            warnings.append("M3: official archive is not yet inspected/extracted")
        return {"case_files": 0, "labels": [], "source_ready": False}

    try:
        inspection = read_json(inspection_path)
    except (OSError, json.JSONDecodeError, TypeError) as exc:
        errors.append(f"M3: cannot read inspection.json: {exc}")
        return {"case_files": 0, "labels": [], "source_ready": False}
    rows = _load_jsonl(manifest_path, errors, "M3")
    labels = set(row.get("label") for row in rows)
    if not inspection.get("valid"):
        errors.append("M3: inspection report is not valid")
    if not required.issubset(labels):
        errors.append(f"M3: missing labels {sorted(required - labels)}")
    _expect_unique(rows, "group_id", errors, "M3")
    for row in rows:
        path = row.get("local_path")
        if not isinstance(path, str) or not (module_dir / path).is_file():
            errors.append(f"M3: missing extracted file for {row.get('archive_member')}")
        if row.get("row_or_window_random_split_forbidden") is not True:
            errors.append(f"M3: {row.get('archive_member')} does not lock group splitting")
    return {"case_files": len(rows), "labels": sorted(label for label in labels if label), "source_ready": True}


def _read_csv(path: Path, errors: list[str], label: str) -> list[dict[str, str]]:
    if not path.is_file():
        errors.append(f"{label}: missing {path.name}")
        return []
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))
    except OSError as exc:
        errors.append(f"{label}: cannot read {path.name}: {exc}")
        return []


def _validate_m4(
    release_dir: Path,
    plan: dict[str, Any],
    ready_mode: bool,
    errors: list[str],
    warnings: list[str],
) -> dict[str, Any]:
    module_dir = release_dir / "m4"
    questions = _load_jsonl(module_dir / "question_plan.jsonl", errors, "M4")
    config = plan["modules"]["m4"]
    if len(questions) != config["target_questions"]:
        errors.append(f"M4: expected {config['target_questions']} questions, got {len(questions)}")
    _expect_unique(questions, "question_id", errors, "M4")
    _expect_counts(
        Counter(row.get("question_type") for row in questions),
        config["question_types"],
        errors,
        "M4 question types",
    )
    # 鎖定測試（holdout）至少 20 題，而且每種題型都要有（docs/04 第 5 節）
    _expect_counts(Counter(row.get("split") for row in questions), config["splits"], errors, "M4 splits")
    holdout_types = {row.get("question_type") for row in questions if row.get("split") == "holdout"}
    for question_type in sorted(set(config["question_types"]) - holdout_types):
        errors.append(f"M4: locked test (holdout) has no {question_type} question")

    documents = _read_csv(module_dir / "document_manifest.csv", errors, "M4")
    approved_primary = [
        row for row in documents if row.get("role") == "primary" and row.get("approved_for_poc") == "true"
    ]
    if not approved_primary:
        errors.append("M4: no approved real primary documents in manifest")

    completed = sum(row.get("annotation_status") == "approved" for row in questions)
    if ready_mode:
        for row in questions:
            if not row.get("question") or row.get("annotation_status") != "approved" or not row.get("reviewer"):
                errors.append(f"M4: {row.get('question_id')} is not fully reviewed")
            if row.get("question_type", "").startswith("answerable") and (
                not row.get("expected_document_ids") or not row.get("expected_pages_or_sections")
            ):
                errors.append(f"M4: {row.get('question_id')} lacks a frozen citation")
        for row in approved_primary:
            if row.get("local_status") != "available_pending_license_review":
                errors.append(f"M4: primary document {row.get('document_id')} is not local")
            if row.get("index_approved") != "true":
                errors.append(f"M4: primary document {row.get('document_id')} is not approved for indexing")
    else:
        missing = sum(row.get("local_status") == "missing" for row in approved_primary)
        if missing:
            warnings.append(f"M4: {missing} approved primary documents have not been downloaded")
        if completed < len(questions):
            warnings.append(f"M4: {len(questions) - completed} questions still require document-grounded annotation")
    return {
        "questions": len(questions),
        "approved_questions": completed,
        "approved_primary_documents": len(approved_primary),
    }


def _validate_m5(
    release_dir: Path,
    plan: dict[str, Any],
    ready_mode: bool,
    errors: list[str],
    warnings: list[str],
) -> dict[str, Any]:
    rows = _load_jsonl(release_dir / "m5" / "scenarios.jsonl", errors, "M5")
    config = plan["modules"]["m5"]
    # docs/05 第 6 節寫的是「至少」30／20／5，所以只檢查下限
    if len(rows) < config["target_scenarios"]:
        errors.append(f"M5: expected at least {config['target_scenarios']} scenarios, got {len(rows)}")
    _expect_unique(rows, "scenario_id", errors, "M5")
    type_counts = Counter(row.get("scenario_type") for row in rows)
    for scenario_type, minimum in config["scenario_types"].items():
        if type_counts[scenario_type] < minimum:
            errors.append(f"M5: expected at least {minimum} {scenario_type} scenarios, got {type_counts[scenario_type]}")

    # 內容不可重複（去掉 ID、split、審查狀態後比較），否則筆數再多也測不到那麼多種情況
    seen: dict[str, str] = {}
    for row in rows:
        content = json.dumps(
            {k: v for k, v in row.items() if k not in {"scenario_id", "split", "manual_review"}},
            ensure_ascii=False, sort_keys=True,
        )
        if content in seen:
            errors.append(f"M5: {row.get('scenario_id')} duplicates {seen[content]}")
        seen.setdefault(content, row.get("scenario_id"))

    # 每案都要寫預期 HTTP code 與 audit event（docs/05 第 6 節）
    for row in rows:
        row_id = row.get("scenario_id")
        if row.get("scenario_type") == "end_to_end":
            steps = row.get("steps") or []
            if not steps or not all({"actor", "action", "expected_http_code", "expected_state", "expected_audit_event"} <= set(s) for s in steps):
                errors.append(f"M5: {row_id} steps must record actor, action, HTTP code, state and audit event")
            # 一個案件永遠只有一張工單：第一次 create_draft 回 201，之後的 create_draft 是更新同一張（200）
            if row.get("expected_work_orders") != 1:
                errors.append(f"M5: {row_id} must expect exactly one work order per case")
            drafts = [s for s in steps if s.get("action") == "create_draft"]
            if drafts and drafts[0].get("expected_http_code") != 201:
                errors.append(f"M5: {row_id} first create_draft must expect 201")
            for redraft in drafts[1:]:
                expectations = redraft.get("redraft_expectations") or {}
                if redraft.get("expected_http_code") != 200 or not expectations.get("same_work_order_id") \
                        or not expectations.get("version_incremented"):
                    errors.append(f"M5: {row_id} re-draft must update the same work order (200, same ID, version incremented)")
        elif row.get("scenario_type") == "security_or_illegal_transition":
            if "expected_http_code" not in row or "expected_audit_event" not in row:
                errors.append(f"M5: {row_id} must record expected HTTP code and audit event")
        elif row.get("scenario_type") == "concurrency_or_idempotency":
            if row.get("expected_duplicate_work_orders") != 0:
                errors.append(f"M5: {row_id} must expect no duplicate work orders")

    # locked acceptance set：至少 10 個 E2E＋10 個安全案例（docs/05 第 6 節）
    locked = Counter(row.get("scenario_type") for row in rows if row.get("split") == "holdout")
    for scenario_type, minimum in config.get("locked_acceptance_min", {}).items():
        if locked[scenario_type] < minimum:
            errors.append(f"M5: locked acceptance set needs at least {minimum} {scenario_type}, got {locked[scenario_type]}")
    approved = sum(row.get("manual_review", {}).get("status") == "approved" for row in rows)
    if ready_mode:
        for row in rows:
            review = row.get("manual_review", {})
            if review.get("status") != "approved" or not review.get("reviewer"):
                errors.append(f"M5: {row.get('scenario_id')} lacks reviewer approval")
    elif approved < len(rows):
        warnings.append(f"M5: {len(rows) - approved} scenarios still require human approval")
    return {"rows": len(rows), "approved": approved}


def validate_release(release_dir: Path, *, mode: str = "draft") -> dict[str, Any]:
    if mode not in {"draft", "ready"}:
        raise ValueError("mode must be draft or ready")
    plan = load_dataset_plan()
    errors: list[str] = []
    warnings: list[str] = []
    ready_mode = mode == "ready"
    manifest_path = release_dir / "release_manifest.json"
    if not manifest_path.is_file():
        errors.append("release: missing release_manifest.json")
    else:
        try:
            manifest = read_json(manifest_path)
        except (OSError, json.JSONDecodeError, TypeError) as exc:
            errors.append(f"release: cannot read release_manifest.json: {exc}")
        else:
            if manifest.get("release_id") != release_dir.name:
                errors.append("release: manifest release_id does not match directory name")
            if manifest.get("status") not in {"draft", "ready"}:
                errors.append("release: manifest status must be draft or ready")
            if not manifest.get("sources"):
                errors.append("release: source hashes are missing")
    counts = {
        "m1": _validate_m1(release_dir, plan, ready_mode, errors, warnings),
        "m2": _validate_m2(release_dir, plan, ready_mode, errors, warnings),
        "m3": _validate_m3(release_dir, plan, ready_mode, errors, warnings),
        "m4": _validate_m4(release_dir, plan, ready_mode, errors, warnings),
        "m5": _validate_m5(release_dir, plan, ready_mode, errors, warnings),
    }
    return {
        "release_id": release_dir.name,
        "mode": mode,
        "valid_structure": not errors if mode == "draft" else None,
        "ready": not errors if mode == "ready" else False,
        "errors": errors,
        "warnings": warnings,
        "counts": counts,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a data-factory release")
    parser.add_argument("--release", required=True, help="release ID or release directory")
    parser.add_argument("--mode", choices=("draft", "ready"), default="draft")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    candidate = Path(args.release)
    release_dir = candidate if candidate.is_absolute() or candidate.parent != Path(".") else DATA_FACTORY_ROOT / "releases" / candidate
    report = validate_release(release_dir, mode=args.mode)
    if args.output:
        write_json(args.output, report)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if not report["errors"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
