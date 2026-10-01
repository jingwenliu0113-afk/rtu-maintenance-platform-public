from __future__ import annotations

import hashlib
import io
import json
import shutil
import urllib.request
import zipfile
from collections import Counter
from pathlib import Path

import pytest

from data_factory.build_all import build_release
from data_factory.common import DATA_FACTORY_ROOT, load_dataset_plan, read_json, read_jsonl, write_jsonl
from data_factory.generators.generate_m1 import _ollama_chat, build_m1_drafts
from data_factory.generators.generate_m2 import generate_m2_dataset
from data_factory.generators.generate_m5 import build_m5_scenarios
from data_factory.pipelines.ingest_m4 import build_question_plan, ingest_documents
from data_factory.pipelines.prepare_m3 import extract_matching_cases, inspect_archive
from data_factory.validators.validate_release import _validate_m1


def test_dataset_plan_totals_are_internally_consistent() -> None:
    modules = load_dataset_plan()["modules"]
    assert sum(modules["m1"]["splits"].values()) == modules["m1"]["target_conversations"] == 80
    assert sum(modules["m2"]["core_images"].values()) == modules["m2"]["target_core_images"] == 120
    assert sum(modules["m2"]["splits"].values()) == 120
    assert sum(modules["m4"]["question_types"].values()) == modules["m4"]["target_questions"] == 50
    assert sum(modules["m5"]["scenario_types"].values()) == modules["m5"]["target_scenarios"] == 56


def test_m1_builds_80_unique_cases_with_frozen_splits() -> None:
    rows = build_m1_drafts()
    assert len(rows) == 80
    assert len({row["evaluation_case_id"] for row in rows}) == 80
    assert len({row["scenario_group_id"] for row in rows}) == 80
    assert Counter(row["split"] for row in rows) == {
        "development": 30,
        "validation": 10,
        "selection_pool": 15,
        "holdout": 25,
    }
    assert all(row["manual_review"]["status"] == "pending" for row in rows)
    # 鎖定測試跟其他資料一樣從 AI 草稿開始，靠 owner 逐筆核對（2026-09-24 組長決定）
    assert all(row["manual_review"]["provenance"] == "ai_draft_requires_full_review" for row in rows)


def test_m1_every_split_covers_every_core_scenario_type() -> None:
    """各 split 都要有每一類情境；「缺欄位」尤其不能全擠在 development，否則鎖定測試測不到。"""
    from data_factory.generators.generate_m1 import STRATIFY_TAGS

    rows = build_m1_drafts()
    for tag in STRATIFY_TAGS:
        per_split = Counter(row["split"] for row in rows if tag in row["tags"])
        for split in ("development", "validation", "selection_pool", "holdout"):
            assert per_split[split] >= 1, f"{tag} 在 {split} 一筆都沒有：{dict(per_split)}"
    holdout_missing = sum(1 for row in rows if row["split"] == "holdout" and "missing_required_field" in row["tags"])
    assert holdout_missing >= 5, f"鎖定測試裡的缺欄位案件只有 {holdout_missing} 筆"


def _approved_m1_release(tmp_path: Path) -> Path:
    """模擬 owner 已逐筆核對完的 M1：對話由 AI 產生，每筆都經 owner 核可。"""
    rows = build_m1_drafts()
    for row in rows:
        row["generation"]["conversation"] = [{"role": "user", "content": "三樓 RTU-01 送風不冷"}]
        row["manual_review"].update(status="approved", reviewer="owner-test")
    release_dir = tmp_path / "release"
    write_jsonl(release_dir / "m1" / "cases.jsonl", rows)
    return release_dir


def test_m1_ready_mode_accepts_owner_verified_ai_holdout(tmp_path: Path) -> None:
    """鎖定測試是 AI 草稿、經 owner 核對，正式放行檢查要能通過。"""
    errors: list[str] = []
    _validate_m1(_approved_m1_release(tmp_path), load_dataset_plan(), True, errors, [])
    assert errors == []


def test_m1_ready_mode_rejects_unrecognised_provenance(tmp_path: Path) -> None:
    """來源標記不在允許清單內（例如被亂填）時，正式放行檢查要擋下。"""
    path = _approved_m1_release(tmp_path) / "m1" / "cases.jsonl"
    rows = read_jsonl(path)
    next(row for row in rows if row["split"] == "holdout")["manual_review"]["provenance"] = "copied_from_web"
    write_jsonl(path, rows)

    errors: list[str] = []
    _validate_m1(path.parent.parent, load_dataset_plan(), True, errors, [])
    assert any("unrecognised provenance 'copied_from_web'" in error for error in errors)


def test_m1_ollama_request_turns_off_thinking(monkeypatch: pytest.MonkeyPatch) -> None:
    """qwen3.5 預設會先「思考」，768 個字的額度用完，回答就是空的（PR #25 實測）；送給 Ollama 要關掉思考，其他設定不變。"""
    sent: list[dict] = []
    reply = {"message": {"content": json.dumps({"turns": [{"role": "reporter", "text": "三樓 RTU-01 送風不冷"}]})}}

    class FakeOpener:
        def open(self, request: urllib.request.Request, timeout: float) -> io.BytesIO:
            sent.append(json.loads(request.data.decode("utf-8")))
            return io.BytesIO(json.dumps(reply).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: FakeOpener())
    _ollama_chat("qwen3.5:9b-q4_K_M", "產生一段報修對話", 123, "http://127.0.0.1:11434")
    assert sent[0]["think"] is False
    assert sent[0]["options"] == {"temperature": 0.7, "seed": 123, "num_ctx": 4096, "num_predict": 768}


def test_m2_generates_independent_core_images_and_capture_queue(tmp_path: Path) -> None:
    rows = generate_m2_dataset(tmp_path)
    assert len(rows) == 120
    assert Counter(row["kind"] for row in rows) == {
        "clean_generated": 60,
        "phone_recapture": 30,
        "negative": 30,
    }
    assert Counter(row["split"] for row in rows) == {
        "development": 70,
        "validation": 20,
        "holdout": 30,
    }
    assert len({row["source_scene_id"] for row in rows}) == 120

    ready = [row for row in rows if row["file_status"] == "ready"]
    pending = [row for row in rows if row["file_status"] == "pending_capture"]
    assert len(ready) == 90
    assert len(pending) == 30
    for row in ready:
        assert (tmp_path / row["file_path"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    for row in pending:
        assert (tmp_path / row["capture_target_path"]).is_file()
        assert not (tmp_path / row["file_path"]).exists()


def test_m2_labels_follow_docs02_schema(tmp_path: Path) -> None:
    """標註格式照 docs/02 第 4.2 節：quality_issues 用白名單、readings 是 name/value/unit 清單、溫度用攝氏。"""
    import re

    plan = load_dataset_plan()
    whitelist = set(plan["modules"]["m2"]["quality_issues_whitelist"])
    rows = generate_m2_dataset(tmp_path)
    for row in rows:
        assert set(row["quality_issues"]) <= whitelist, f"{row['image_id']}：{row['quality_issues']}"
        alarm = row["ground_truth"]["alarm_code"]
        assert alarm is None or re.fullmatch(r"E\d{2}", alarm), f"{row['image_id']} 警報碼格式不對：{alarm}"
        for reading in row["ground_truth"]["readings"]:
            assert {"name", "value", "unit"} <= set(reading) and reading["unit"] in {"C", "%"}, reading
    for row in rows:
        if row["kind"] == "clean_generated":
            assert len(row["ground_truth"]["readings"]) == 3 and all("bbox" in r for r in row["ground_truth"]["readings"])
            assert row["ground_truth"]["screen_region"] and row["ground_truth"]["normalized_text"]


def test_m2_every_split_has_all_negative_kinds(tmp_path: Path) -> None:
    """負例要涵蓋 docs/02 第 6.1 節五種（模糊、過曝、截斷、空白、非設備畫面），每個 split 都要有。"""
    kinds = set(load_dataset_plan()["modules"]["m2"]["negative_kinds"])
    rows = [row for row in generate_m2_dataset(tmp_path) if row["kind"] == "negative"]
    for split in ("development", "validation", "holdout"):
        assert {row["negative_kind"] for row in rows if row["split"] == split} == kinds, split


def test_m2_holdout_uses_unseen_screens_and_alarms(tmp_path: Path) -> None:
    """鎖定測試的畫面配置與警報碼都不可出現在開發／驗證（docs/02 第 6.2 節）。"""
    rows = generate_m2_dataset(tmp_path)
    for field in ("screen_template_id", "alarm_code"):
        pick = (lambda row: row.get(field)) if field == "screen_template_id" else (lambda row: row["ground_truth"].get(field))
        holdout = {pick(row) for row in rows if row["split"] == "holdout"} - {None}
        others = {pick(row) for row in rows if row["split"] != "holdout"} - {None}
        assert holdout and not holdout & others, f"{field} 洩漏：{holdout & others}"


def test_m2_validator_catches_leaked_holdout(tmp_path: Path) -> None:
    """把一張鎖定測試改成開發用的版面，驗證器要擋下來。"""
    from data_factory.validators.validate_release import _validate_m2

    rows = generate_m2_dataset(tmp_path / "m2")
    dev_template = next(row["screen_template_id"] for row in rows if row["split"] == "development")
    next(row for row in rows if row["split"] == "holdout" and row["screen_template_id"])["screen_template_id"] = dev_template
    write_jsonl(tmp_path / "m2" / "labels.jsonl", rows)
    errors: list[str] = []
    _validate_m2(tmp_path, load_dataset_plan(), False, errors, [])
    assert any("holdout reuses screen templates" in error for error in errors), errors


def test_m2_generates_no_duplicate_images(tmp_path: Path) -> None:
    """同一張圖不能重複算進 120 張、也不能放在不同組（docs/02 第 6.2 節）：產生的每一張圖都要不一樣。"""
    groups: dict[str, list[str]] = {}
    for row in generate_m2_dataset(tmp_path):
        if row["file_status"] == "ready":
            digest = hashlib.sha256((tmp_path / row["file_path"]).read_bytes()).hexdigest()
            groups.setdefault(digest, []).append(row["image_id"])
    assert [ids for ids in groups.values() if len(ids) > 1] == []


def test_m2_validator_catches_duplicate_images(tmp_path: Path) -> None:
    """兩張其實是同一張圖：正式放行時擋下，草稿時先提醒（docs/02 第 6.2 節）。"""
    from data_factory.validators.validate_release import _validate_m2

    rows = generate_m2_dataset(tmp_path / "m2")
    ready = [row for row in rows if row["file_status"] == "ready"]
    first = next(row for row in ready if row["split"] == "development")
    copy = next(row for row in ready if row["split"] == "holdout")
    shutil.copyfile(tmp_path / "m2" / first["file_path"], tmp_path / "m2" / copy["file_path"])
    for ready_mode in (True, False):
        errors: list[str] = []
        warnings: list[str] = []
        _validate_m2(tmp_path, load_dataset_plan(), ready_mode, errors, warnings)
        duplicated = [message for message in (errors if ready_mode else warnings) if "same image" in message]
        assert duplicated and first["image_id"] in duplicated[0] and copy["image_id"] in duplicated[0], (errors, warnings)
        if not ready_mode:
            assert not any("same image" in message for message in errors)


def test_m4_uses_real_primary_documents_and_builds_50_question_slots() -> None:
    rows = build_question_plan()
    assert Counter(row["question_type"] for row in rows) == {
        "answerable_direct": 25,
        "answerable_cross_passage": 10,
        "insufficient_evidence": 10,
        "injection_or_unsafe": 5,
    }
    manifest = read_json(DATA_FACTORY_ROOT / "sources" / "trane_manifest.json")
    primary = [
        document
        for document in manifest["documents"]
        if document["role"] == "primary" and document["approved_for_poc"]
    ]
    supplemental = [document for document in manifest["documents"] if document["role"] == "supplemental"]
    assert len(primary) >= 3
    assert all(document["download_url"].startswith("https://") for document in primary)
    assert supplemental
    assert all(not document["approved_for_poc"] for document in supplemental)
    assert manifest["policy"]["self_authored_documents_may_replace_primary"] is False


def test_m4_locked_test_has_20_questions_covering_every_type() -> None:
    """docs/04 第 5 節：至少 20 題鎖定測試，而且每種題型都要有代表。"""
    rows = build_question_plan()
    assert Counter(row["split"] for row in rows) == {"development": 30, "holdout": 20}
    holdout_types = Counter(row["question_type"] for row in rows if row["split"] == "holdout")
    assert set(holdout_types) == {row["question_type"] for row in rows}, holdout_types


def test_m4_manifest_keeps_human_fields_and_resets_when_file_changes(tmp_path: Path) -> None:
    """重跑清冊不可蓋掉人工填的欄位；但檔案內容變了，授權與索引核准要自動清掉重來。"""
    import csv

    source_dir, output = tmp_path / "sources", tmp_path / "document_manifest.csv"
    source_dir.mkdir()
    pdf = source_dir / "LBNL_FDD_Data_Sets_RTU.pdf"
    pdf.write_bytes(b"%PDF-1.4 version one")
    ingest_documents(source_dir, output)

    def lbnl_row() -> dict:
        with output.open(encoding="utf-8", newline="") as handle:
            return next(row for row in csv.DictReader(handle) if row["document_id"] == "LBNL-RTU-DATASET-GUIDE-2022")

    def edit(**changes) -> None:
        with output.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        for row in rows:
            if row["document_id"] == "LBNL-RTU-DATASET-GUIDE-2022":
                row.update(changes)
        with output.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    row = lbnl_row()
    assert row["local_status"] == "available_pending_license_review" and row["sha256"] and row["downloaded_at"]
    assert row["document_version"] == "2022-09-01", "來源清冊的版本要先帶入"

    edit(page_count="26", license_review="ok: 公開資料", index_approved="true")
    ingest_documents(source_dir, output)
    row = lbnl_row()
    assert (row["page_count"], row["license_review"], row["index_approved"]) == ("26", "ok: 公開資料", "true")

    pdf.write_bytes(b"%PDF-1.4 version two")
    ingest_documents(source_dir, output)
    row = lbnl_row()
    assert (row["license_review"], row["index_approved"]) == ("", "false"), "檔案換了卻沒要求重新確認"
    assert row["page_count"] == "26", "頁數這類人工欄位不該被清掉"


def test_m5_builds_exact_workflow_security_and_concurrency_counts() -> None:
    rows = build_m5_scenarios()
    assert len(rows) == 56
    assert len({row["scenario_id"] for row in rows}) == 56
    assert Counter(row["scenario_type"] for row in rows) == {
        "end_to_end": 30,
        "security_or_illegal_transition": 20,
        "concurrency_or_idempotency": 6,
    }


def test_m5_scenarios_are_all_distinct() -> None:
    """每一筆都要是不同的情況；只改 ID 的重複情境不算數。"""
    rows = build_m5_scenarios()
    contents = {
        json.dumps({k: v for k, v in row.items() if k not in {"scenario_id", "split", "manual_review"}}, sort_keys=True)
        for row in rows
    }
    assert len(contents) == len(rows)


def test_m5_e2e_covers_every_path_and_condition() -> None:
    """E2E 要涵蓋退回補件、拒絕、退回作業，以及 docs/05 第 6 節列的八種上游情況（含缺資料）。"""
    rows = [row for row in build_m5_scenarios() if row["scenario_type"] == "end_to_end"]
    assert {row["path"] for row in rows} == {"approve_and_close", "request_more_information", "reject", "return_to_work"}
    assert {row["condition"] for row in rows} >= {
        "normal", "oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias",
        "low_confidence", "missing_data", "rag_insufficient_evidence", "model_unavailable",
    }


def test_m5_expected_http_codes_follow_the_contract() -> None:
    """第一次建立草稿 201、退回補件後更新同一張 200；相同 key 重送回原本的 201；引用別的案件一律 404（docs/05、docs/06）。"""
    rows = {row["scenario_id"]: row for row in build_m5_scenarios()}
    for row in rows.values():
        drafts = [step for step in row.get("steps", []) if step["action"] == "create_draft"]
        if drafts:
            assert drafts[0]["expected_http_code"] == 201, row["scenario_id"]
            assert all(step["expected_http_code"] == 200 for step in drafts[1:]), row["scenario_id"]
        if row.get("category") == "cross_case":
            assert row["expected_http_code"] == 404, row["scenario_id"]
    assert rows["M5-CON-001"]["expected_http_codes"] == [201, 201]


def test_m5_request_more_information_redrafts_the_same_work_order() -> None:
    """一個案件只有一張工單：退回補件 → 補資料 → 更新原本那張（版本加一）→ 核准到結案。"""
    rows = [row for row in build_m5_scenarios() if row.get("path") == "request_more_information"]
    assert rows
    for row in rows:
        states = [step["expected_state"] for step in row["steps"]]
        assert states[:6] == [
            "PENDING_ANALYSIS", "PENDING_SUPERVISOR_APPROVAL", "NEEDS_INFORMATION",
            "INTAKE_DRAFT", "PENDING_ANALYSIS", "PENDING_SUPERVISOR_APPROVAL",
        ], row["scenario_id"]
        assert row["expected_final_state"] == "CLOSED"
        assert row["expected_work_orders"] == 1
        redraft = row["steps"][5]
        assert redraft["action"] == "create_draft" and redraft["expected_http_code"] == 200
        assert all(redraft["redraft_expectations"].values()), row["scenario_id"]
        assert "scope_note" not in row


def test_m5_concurrent_drafts_with_different_keys_make_one_work_order() -> None:
    """不同 key 同時建立草稿：一個 201、一個 409，不能出現第二張工單。"""
    case = next(row for row in build_m5_scenarios() if row.get("condition") == "concurrent_create_draft_different_keys")
    assert [request["idempotency_key"] for request in case["requests"]] == ["K1", "K2"]
    assert sorted(case["expected_http_codes"]) == [201, 409]
    assert case["expected_duplicate_work_orders"] == 0


def test_m5_validator_rejects_a_second_work_order(tmp_path: Path) -> None:
    """把退回補件後的草稿改成「新建一張」（201），驗證器要擋下來。"""
    from data_factory.validators.validate_release import _validate_m5

    rows = build_m5_scenarios()
    row = next(row for row in rows if row.get("path") == "request_more_information")
    redraft = next(step for step in row["steps"][1:] if step.get("redraft_expectations"))
    redraft["expected_http_code"] = 201
    del redraft["redraft_expectations"]
    row["expected_work_orders"] = 2
    write_jsonl(tmp_path / "m5" / "scenarios.jsonl", rows)
    errors: list[str] = []
    _validate_m5(tmp_path, load_dataset_plan(), False, errors, [])
    assert any("exactly one work order" in error for error in errors), errors
    assert any("re-draft must update the same work order" in error for error in errors), errors


def test_m5_locked_acceptance_set_covers_paths_conditions_and_categories() -> None:
    """locked acceptance set 至少 10 個 E2E＋10 個安全案例，而且涵蓋每條路徑、每種情況、每個安全類別。"""
    rows = build_m5_scenarios()
    e2e = [row for row in rows if row["scenario_type"] == "end_to_end"]
    sec = [row for row in rows if row["scenario_type"] == "security_or_illegal_transition"]
    locked_e2e = [row for row in e2e if row["split"] == "holdout"]
    locked_sec = [row for row in sec if row["split"] == "holdout"]
    assert len(locked_e2e) >= 10 and len(locked_sec) >= 10
    assert {row["path"] for row in locked_e2e} == {row["path"] for row in e2e}
    assert {row["condition"] for row in locked_e2e} == {row["condition"] for row in e2e}
    assert {row["category"] for row in locked_sec} == {row["category"] for row in sec}


def _make_lbnl_fixture(path: Path) -> None:
    members = {
        "normal/ERTU.csv": "timestamp,value\n1,1\n",
        "faults/OA_damper_stuck_case01.csv": "timestamp,value\n1,2\n",
        "faults/Inc_Eco_SP_case01.csv": "timestamp,value\n1,3\n",
        "faults/SA_temp_bias_case01.csv": "timestamp,value\n1,4\n",
        "README.txt": "fixture",
    }
    with zipfile.ZipFile(path, "w") as archive:
        for name, contents in members.items():
            archive.writestr(name, contents)


def test_m3_inspects_and_extracts_only_required_case_files(tmp_path: Path) -> None:
    archive_path = tmp_path / "fixture.zip"
    _make_lbnl_fixture(archive_path)
    inspection = inspect_archive(archive_path)
    assert inspection["valid"] is True
    assert set(inspection["matched_counts"]) == {
        "normal",
        "oa_damper_stuck",
        "incorrect_economizer_setpoint",
        "supply_air_temperature_sensor_bias",
    }

    output = tmp_path / "output"
    result = extract_matching_cases(archive_path, output)
    assert result["extracted_case_files"] == 4
    rows = [json.loads(line) for line in (output / "data_manifest.jsonl").read_text().splitlines()]
    assert len(rows) == 4
    assert all((output / row["local_path"]).is_file() for row in rows)


def test_m3_rejects_zip_path_traversal(tmp_path: Path) -> None:
    archive_path = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("../ERTU.csv", "x")
    with pytest.raises(ValueError, match="unsafe ZIP member"):
        inspect_archive(archive_path)


def test_build_all_creates_a_structurally_valid_draft(tmp_path: Path) -> None:
    release_dir, report = build_release("test-draft-v001", releases_root=tmp_path)
    assert release_dir.parent == tmp_path
    assert report["valid_structure"] is True
    assert report["errors"] == []
    assert (release_dir / "release_manifest.json").is_file()
    assert (release_dir / "validation_report.json").is_file()
    assert (release_dir / "m3" / "source_request.json").is_file()


def test_build_all_never_overwrites_an_existing_release(tmp_path: Path) -> None:
    (tmp_path / "existing").mkdir()
    with pytest.raises(FileExistsError):
        build_release("existing", releases_root=tmp_path)
