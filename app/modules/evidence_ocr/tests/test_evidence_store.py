"""
證據存放（evidence_store.py）：存原檔、SHA-256、讀取、列表、OCR 結果只增不改。
全部寫在暫存資料夾，不碰真的 runtime/evidence/。

    pytest app/modules/evidence_ocr/tests/test_evidence_store.py -q
"""

import hashlib
import json

import pytest

from app.modules.evidence_ocr import evidence_store

CASE_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CASE_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


@pytest.fixture(autouse=True)
def isolated_evidence_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    return tmp_path / "evidence"


def save(case_id: str = CASE_A, data: bytes = b"\xff\xd8\xff fake jpeg") -> dict:
    return evidence_store.save_upload(case_id, data, filename="面板.jpg", content_type="image/jpeg", extension=".jpg",
                                      width=4032, height=3024, created_by="reporter_a", asset_id="RTU-01")


def test_save_keeps_original_bytes_and_hash(isolated_evidence_dir):
    data = b"\xff\xd8\xff original photo bytes"
    record = save(data=data)
    saved = isolated_evidence_dir / record["evidence_id"] / "original.jpg"
    assert saved.read_bytes() == data
    assert record["sha256"] == hashlib.sha256(data).hexdigest()
    assert evidence_store.image_path(record) == saved


def test_record_has_the_database_columns():
    """欄位跟資料表 evidence 一樣（db/migrations/001_core_tables.sql），第 8 步接資料庫時直接對應。"""
    record = save()
    assert {"evidence_id", "case_id", "file_path", "sha256", "content_type", "created_by", "created_at"} <= record.keys()
    assert record["source"] == "internal_web" and record["ocr_results"] == []


def test_record_is_saved_as_utf8_json(isolated_evidence_dir):
    record = save()
    text = (isolated_evidence_dir / record["evidence_id"] / "record.json").read_text(encoding="utf-8")
    assert json.loads(text)["filename"] == "面板.jpg"


def test_load_and_list_by_case():
    first, second, other = save(CASE_A), save(CASE_A), save(CASE_B)
    assert evidence_store.load_record(first["evidence_id"])["evidence_id"] == first["evidence_id"]
    assert [r["evidence_id"] for r in evidence_store.list_case_records(CASE_A)] == [first["evidence_id"],
                                                                                    second["evidence_id"]]
    assert [r["evidence_id"] for r in evidence_store.list_case_records(CASE_B)] == [other["evidence_id"]]


def test_unknown_or_suspicious_ids_are_not_found():
    save()
    for evidence_id in ("unknown", "../../etc/passwd", "11111111-1111-4111-8111-111111111111", ""):
        assert evidence_store.load_record(evidence_id) is None


def test_ocr_results_are_appended_not_overwritten():
    """docs/02 第 5.5 節：保留模型原始結果。重跑 OCR 會多一筆，舊的還在。"""
    record = save()
    first = evidence_store.add_ocr_result(record["evidence_id"], model_version="v1", data={"alarm_code": "E07"},
                                          confidence=0.9, processing_ms=100, warnings=[])
    second = evidence_store.add_ocr_result(record["evidence_id"], model_version="v2", data={"alarm_code": None},
                                           confidence=None, processing_ms=120, warnings=["w"])
    reloaded = evidence_store.load_record(record["evidence_id"])
    assert [r["model_version"] for r in reloaded["ocr_results"]] == ["v1", "v2"]
    assert evidence_store.latest_ocr_result(reloaded)["ocr_result_id"] == second["ocr_result_id"]
    assert first["ocr_result_id"] != second["ocr_result_id"]
    assert first["review_status"] == "unreviewed"


def test_latest_is_none_before_any_ocr():
    assert evidence_store.latest_ocr_result(save()) is None


def test_empty_store_lists_nothing():
    assert evidence_store.list_case_records(CASE_A) == []
