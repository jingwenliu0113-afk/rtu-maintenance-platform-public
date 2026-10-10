"""
同時存辨識結果（組長 10/5 審查 PR #32）：「讀出 → 追加 → 存」整段要鎖住，兩個請求同時存，兩筆都要留下；
不同的程式（程序）同時存也一樣。第 8 步起鎖的是資料庫的列（evidence_store.locked），資料夾裡只有原圖。

    pytest app/modules/evidence_ocr/tests/test_ocr_concurrency.py -q
"""

import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest


from app.common.auth import DEMO_ACCOUNTS
from app.modules.evidence_ocr import evidence_store, ocr_engine, router
from app.modules.evidence_ocr.tests.test_evidence_flow import fake_tesseract, upload
from app.modules.evidence_ocr.tests.test_router import login

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(ocr_engine, "run_tesseract", fake_tesseract)
    monkeypatch.setattr(router, "OCR_METHOD", "baseline")   # 這裡測流程，固定用 baseline（改良版另外在 test_improved.py 測）


@pytest.fixture
def evidence_id():
    return upload(login("reporter_a"))


@pytest.fixture
def slow_read(monkeypatch):
    """
    讀出紀錄之後停 0.2 秒，讓兩個請求一定會「都讀完、才開始寫」。
    沒有鎖的話，後寫的那個會蓋掉先寫的（組長重現的情況：2 次 OCR 都成功、最後只留 1 筆）。
    """
    original = evidence_store.load_record

    def load_then_wait(evidence_id):
        record = original(evidence_id)
        time.sleep(0.2)
        return record

    monkeypatch.setattr(evidence_store, "load_record", load_then_wait)


def save_ocr(evidence_id: str, number: int = 0) -> dict:
    return evidence_store.add_ocr_result(evidence_id, actor=DEMO_ACCOUNTS["reporter_a"], model_version=f"test-{number}",
                                         data={"alarm_code": None}, confidence=None, processing_ms=0, warnings=[])


def test_two_ocr_results_saved_at_the_same_time_are_both_kept(evidence_id, slow_read):
    start = threading.Barrier(2)

    def save(number):
        start.wait()
        return save_ocr(evidence_id, number)

    with ThreadPoolExecutor(max_workers=2) as pool:
        saved = list(pool.map(save, range(2)))
    results = evidence_store.load_record(evidence_id)["ocr_results"]
    assert sorted(result["ocr_result_id"] for result in results) == sorted(r["ocr_result_id"] for r in saved)


def test_two_ocr_requests_at_the_same_time_both_succeed_and_are_kept(evidence_id, slow_read):
    """兩個人同時按「辨識」：兩次都回 200，回應裡的 ocr_result_id 兩筆都查得到。"""
    browsers = [login("reporter_a"), login("supervisor_a")]
    start = threading.Barrier(2)

    def run(browser):
        start.wait()
        return browser.post(f"/api/v1/evidence/{evidence_id}/ocr")

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(run, browsers))
    assert [response.status_code for response in responses] == [200, 200], [r.text for r in responses]
    results = evidence_store.load_record(evidence_id)["ocr_results"]
    assert len(results) == 2
    assert len({result["ocr_result_id"] for result in results}) == 2


def test_ocr_results_from_separate_processes_are_all_kept(evidence_id):
    """3 個獨立的 Python 程式各存 10 次辨識結果：30 筆都要在（鎖要跨程序才有效；子程式連同一個測試資料庫）。"""
    script = (
        "import sys\n"
        "from app.common.auth import DEMO_ACCOUNTS\n"
        "from app.modules.evidence_ocr import evidence_store\n"
        "for n in range(10):\n"
        "    evidence_store.add_ocr_result(sys.argv[1], actor=DEMO_ACCOUNTS['reporter_a'], model_version='test', "
        "data={'alarm_code': None}, confidence=None, processing_ms=0, warnings=[])\n"
    )
    workers = [subprocess.Popen([sys.executable, "-c", script, evidence_id], cwd=ROOT)
               for _ in range(3)]
    assert all(worker.wait(timeout=60) == 0 for worker in workers)
    results = evidence_store.load_record(evidence_id)["ocr_results"]
    assert len(results) == 30
    assert len({result["ocr_result_id"] for result in results}) == 30


def test_evidence_folder_keeps_only_the_original(evidence_id):
    """辨識結果存在資料庫，照片資料夾裡只有原圖（沒有 record.json、暫存檔、鎖檔）。"""
    for number in range(3):
        save_ocr(evidence_id, number)
    assert [path.name for path in (evidence_store.EVIDENCE_DIR / evidence_id).iterdir()] == ["original.png"]


def test_lock_can_be_entered_again_by_the_same_thread(evidence_id):
    """鎖住之後，同一個執行緒裡呼叫 add_ocr_result（它自己也會上鎖）不會自己等自己。"""
    with evidence_store.locked(evidence_id):
        save_ocr(evidence_id)
    assert len(evidence_store.load_record(evidence_id)["ocr_results"]) == 1


def test_locking_unknown_evidence_is_not_found():
    with pytest.raises(KeyError):
        with evidence_store.locked("00000000-0000-4000-8000-000000000000"):
            pass
    with pytest.raises(KeyError):
        with evidence_store.locked("../../etc"):
            pass


@pytest.fixture
def lock_held_elsewhere(evidence_id, monkeypatch):
    """另一個執行緒一直拿著這筆的鎖；等鎖只等 0.1 秒。"""
    monkeypatch.setattr(evidence_store, "LOCK_TIMEOUT_SECONDS", 0.1)
    holding, release = threading.Event(), threading.Event()

    def hold():
        with evidence_store.locked(evidence_id):
            holding.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    holding.wait(5)
    yield evidence_id
    release.set()
    holder.join()


def test_waiting_too_long_for_the_lock_is_reported(lock_held_elsewhere):
    with pytest.raises(evidence_store.RecordBusy):
        save_ocr(lock_held_elsewhere)


def test_ocr_request_returns_503_when_the_record_stays_busy(lock_held_elsewhere):
    """等不到鎖回 503 EVIDENCE_BUSY、retryable=true，而且沒有存進半筆結果。"""
    response = login("reporter_a").post(f"/api/v1/evidence/{lock_held_elsewhere}/ocr")
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "EVIDENCE_BUSY" and error["retryable"] is True
    assert evidence_store.load_record(lock_held_elsewhere)["ocr_results"] == []
