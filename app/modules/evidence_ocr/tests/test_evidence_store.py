"""
證據存放（evidence_store.py）：原檔存成檔案、資料存在共用資料庫；SHA-256、讀取、列表、OCR 結果只增不改。
原圖寫在暫存資料夾，不碰真的 runtime/evidence/；資料庫用測試資料庫（conftest.py）。

    pytest app/modules/evidence_ocr/tests/test_evidence_store.py -q
"""

import hashlib

import pytest

from app.common.auth import DEMO_ACCOUNTS
from app.modules.evidence_ocr import evidence_store
from app.modules.evidence_ocr.tests.conftest import CASE_OF_REPORTER_A as CASE_A
from app.modules.evidence_ocr.tests.conftest import CASE_OF_REPORTER_B as CASE_B

REPORTER = DEMO_ACCOUNTS["reporter_a"]


@pytest.fixture(autouse=True)
def isolated_evidence_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    return tmp_path / "evidence"


def save(case_id: str = CASE_A, data: bytes = b"\xff\xd8\xff fake jpeg") -> dict:
    return evidence_store.save_upload(case_id, data, filename="面板.jpg", content_type="image/jpeg", extension=".jpg",
                                      width=4032, height=3024, actor=REPORTER, asset_id="RTU-01")


def add_ocr(evidence_id: str, model_version: str, alarm_code: str | None) -> dict:
    return evidence_store.add_ocr_result(evidence_id, actor=REPORTER, model_version=model_version,
                                         data={"alarm_code": alarm_code}, confidence=0.9, processing_ms=100,
                                         warnings=[])


def test_save_keeps_original_bytes_and_hash(isolated_evidence_dir):
    data = b"\xff\xd8\xff original photo bytes"
    record = save(data=data)
    saved = isolated_evidence_dir / record["evidence_id"] / "original.jpg"
    assert saved.read_bytes() == data
    assert record["sha256"] == hashlib.sha256(data).hexdigest()
    assert evidence_store.image_path(record) == saved
    assert [path.name for path in saved.parent.iterdir()] == ["original.jpg"], "資料在資料庫，資料夾裡只有原圖"


def test_reloaded_record_matches_what_was_saved():
    """從資料庫組回來的紀錄，跟剛存的一樣（中文檔名、metadata、資料表欄位都在）。"""
    record = save()
    reloaded = evidence_store.load_record(record["evidence_id"])
    assert reloaded == record
    assert reloaded["filename"] == "面板.jpg" and reloaded["source"] == "internal_web"
    assert {"evidence_id", "case_id", "file_path", "sha256", "content_type", "created_by", "created_at"} <= reloaded.keys()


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
    first = add_ocr(record["evidence_id"], "v1", "E07")
    second = add_ocr(record["evidence_id"], "v2", None)
    reloaded = evidence_store.load_record(record["evidence_id"])
    assert [r["model_version"] for r in reloaded["ocr_results"]] == ["v1", "v2"]
    assert [r["data"]["alarm_code"] for r in reloaded["ocr_results"]] == ["E07", None]
    assert evidence_store.latest_ocr_result(reloaded)["ocr_result_id"] == second["ocr_result_id"]
    assert first["ocr_result_id"] != second["ocr_result_id"]
    assert first["review_status"] == "unreviewed"
    assert evidence_store.record_version(reloaded) == 2


def test_latest_is_none_before_any_ocr():
    assert evidence_store.latest_ocr_result(save()) is None


def test_empty_store_lists_nothing():
    assert evidence_store.list_case_records(CASE_A) == []
