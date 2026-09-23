from __future__ import annotations

import json
import zipfile
from collections import Counter
from pathlib import Path

import pytest

from data_factory.build_all import build_release
from data_factory.common import DATA_FACTORY_ROOT, load_dataset_plan, read_json, read_jsonl, write_jsonl
from data_factory.generators.generate_m1 import build_m1_drafts
from data_factory.generators.generate_m2 import generate_m2_dataset
from data_factory.generators.generate_m5 import build_m5_scenarios
from data_factory.pipelines.ingest_m4 import build_question_plan
from data_factory.pipelines.prepare_m3 import extract_matching_cases, inspect_archive
from data_factory.validators.validate_release import _validate_m1


def test_dataset_plan_totals_are_internally_consistent() -> None:
    modules = load_dataset_plan()["modules"]
    assert sum(modules["m1"]["splits"].values()) == modules["m1"]["target_conversations"] == 80
    assert sum(modules["m2"]["core_images"].values()) == modules["m2"]["target_core_images"] == 120
    assert sum(modules["m2"]["splits"].values()) == 120
    assert sum(modules["m4"]["question_types"].values()) == modules["m4"]["target_questions"] == 50
    assert sum(modules["m5"]["scenario_types"].values()) == modules["m5"]["target_scenarios"] == 55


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


def test_m5_builds_exact_workflow_security_and_concurrency_counts() -> None:
    rows = build_m5_scenarios()
    assert len(rows) == 55
    assert len({row["scenario_id"] for row in rows}) == 55
    assert Counter(row["scenario_type"] for row in rows) == {
        "end_to_end": 30,
        "security_or_illegal_transition": 20,
        "concurrency_or_idempotency": 5,
    }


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
