"""
同時辨識、同時覆核的測試（第 3、4 步）：「讀出 → 檢查 → 存」整段鎖住，兩個請求同時寫，兩筆都要留下；
不同的程式（程序）同時寫也一樣。第 8 步起鎖的是資料庫的列（evidence_store.locked），資料夾裡只有原圖。

    pytest app/modules/evidence_ocr/tests/test_review_concurrency.py -q
"""

import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app.common.auth import DEMO_ACCOUNTS
from app.modules.evidence_ocr import evidence_store, ocr_engine, review, router
from app.modules.evidence_ocr.tests.test_access import uploaded
from app.modules.evidence_ocr.tests.test_evidence_flow import fake_tesseract
from app.modules.evidence_ocr.tests.test_review import current, send
from app.modules.evidence_ocr.tests.test_router import login

ROOT = Path(__file__).resolve().parents[4]
SUPERVISOR = DEMO_ACCOUNTS["supervisor_a"]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(ocr_engine, "run_tesseract", fake_tesseract)
    monkeypatch.setattr(router, "OCR_METHOD", "baseline")   # 這裡測流程，固定用 baseline（改良版另外在 test_improved.py 測）


@pytest.fixture
def evidence_id():
    supervisor = login("supervisor_a")
    evidence_id = uploaded(supervisor)
    assert supervisor.post(f"/api/v1/evidence/{evidence_id}/ocr").status_code == 200
    return evidence_id


def a_review(evidence_id: str, number: int) -> dict:
    """一筆「確認」覆核（照 review.build_review 組，針對最新一次辨識）。"""
    latest = evidence_store.latest_ocr_result(evidence_store.load_record(evidence_id))
    return review.build_review(ocr_result=latest, decision="confirm", corrections={}, reason=f"第 {number} 筆",
                               reviewer_id=f"tester_{number}", role="supervisor", request_id=f"request-{number}",
                               previous=None)


def save_review(evidence_id: str, number: int) -> dict:
    return evidence_store.add_review(evidence_id, a_review(evidence_id, number), SUPERVISOR)


def run_in_processes(script: str, *args: str) -> None:
    """開 3 個獨立的 Python 程式執行 script（連同一個測試資料庫：DATABASE_URL 跟著環境變數傳過去）。"""
    workers = [subprocess.Popen([sys.executable, "-c", script, *args], cwd=ROOT) for _ in range(3)]
    assert all(worker.wait(timeout=60) == 0 for worker in workers)


def test_reviews_saved_at_the_same_time_are_all_kept(evidence_id):
    """8 個執行緒同時存覆核：8 筆都要在，不能後寫的蓋掉先寫的。"""
    start = threading.Barrier(8)

    def save(number):
        start.wait()
        return save_review(evidence_id, number)

    with ThreadPoolExecutor(max_workers=8) as pool:
        saved = list(pool.map(save, range(8)))
    reviews = evidence_store.load_record(evidence_id)["reviews"]
    assert sorted(item["reason"] for item in reviews) == sorted(f"第 {n} 筆" for n in range(8))
    assert sorted(item["version"] for item in saved) == list(range(2, 10)), "每一筆的版本都不一樣"


def test_reviews_from_separate_processes_are_all_kept(evidence_id):
    """3 個獨立的 Python 程式各存 10 筆：30 筆都要在（鎖要跨程序才有效）。"""
    run_in_processes("import sys\n"
                     "from app.modules.evidence_ocr.tests.test_review_concurrency import save_review\n"
                     "for n in range(10):\n"
                     "    save_review(sys.argv[1], n)\n", evidence_id)
    reviews = evidence_store.load_record(evidence_id)["reviews"]
    assert len(reviews) == 30
    assert len({item["review_id"] for item in reviews}) == 30


def test_two_ocr_runs_at_the_same_time_are_both_kept(evidence_id):
    """兩個人同時按「辨識」：兩次都回成功，兩筆辨識結果都留在歷史裡。"""
    browsers = [login("supervisor_a"), login("supervisor_b")]
    start = threading.Barrier(2)

    def run(browser):
        start.wait()
        return browser.post(f"/api/v1/evidence/{evidence_id}/ocr")

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(run, browsers))
    assert [response.status_code for response in responses] == [200, 200]
    results = evidence_store.load_record(evidence_id)["ocr_results"]
    assert len(results) == 3, "fixture 辨識過 1 次，加上這 2 次"
    assert len({result["ocr_result_id"] for result in results}) == 3


def test_ocr_and_review_at_the_same_time_are_both_kept(evidence_id):
    """一個人重新辨識、另一個人同時覆核：辨識結果和覆核紀錄都要留下，不能互相蓋掉。"""
    ocr_browser, review_browser = login("supervisor_a"), login("supervisor_b")
    start = threading.Barrier(2)

    def rerun_ocr():
        start.wait()
        return ocr_browser.post(f"/api/v1/evidence/{evidence_id}/ocr")

    def send_review():
        start.wait()
        return send(review_browser, evidence_id, "confirm", reviewer_id="supervisor_b")

    with ThreadPoolExecutor(max_workers=2) as pool:
        ocr_response, review_response = pool.submit(rerun_ocr), pool.submit(send_review)
        assert (ocr_response.result().status_code, review_response.result().status_code) == (200, 200)
    record = evidence_store.load_record(evidence_id)
    assert (len(record["ocr_results"]), len(record["reviews"])) == (2, 1)


def test_ocr_results_from_separate_processes_are_all_kept(evidence_id):
    """3 個獨立的 Python 程式各存 10 次辨識結果：30 筆加上 fixture 的 1 筆都要在。"""
    run_in_processes("import sys\n"
                     "from app.common.auth import DEMO_ACCOUNTS\n"
                     "from app.modules.evidence_ocr import evidence_store\n"
                     "for n in range(10):\n"
                     "    evidence_store.add_ocr_result(sys.argv[1], actor=DEMO_ACCOUNTS['supervisor_a'], "
                     "model_version='test', data={'alarm_code': None}, confidence=None, processing_ms=0, warnings=[])\n",
                     evidence_id)
    assert len(evidence_store.load_record(evidence_id)["ocr_results"]) == 31


def test_evidence_folder_keeps_only_the_original(evidence_id):
    """覆核存在資料庫，照片資料夾裡只有原圖（沒有 record.json、暫存檔、鎖檔）。"""
    for number in range(5):
        save_review(evidence_id, number)
    assert [path.name for path in (evidence_store.EVIDENCE_DIR / evidence_id).iterdir()] == ["original.png"]


def test_two_supervisors_reviewing_the_same_version_at_once(evidence_id):
    """兩位主管看著同一個版本同時送出：一個成功，另一個 409 VERSION_CONFLICT，不會兩個都說成功卻只存一筆。"""
    browsers = {"supervisor_a": login("supervisor_a"), "supervisor_b": login("supervisor_b")}
    seen = current(browsers["supervisor_a"], evidence_id)["version"]
    start = threading.Barrier(2)

    def send_review(reviewer_id):
        start.wait()
        return send(browsers[reviewer_id], evidence_id, "correct", {"alarm_code": "E01" if reviewer_id[-1] == "a" else "E08"},
                    reviewer_id=reviewer_id, key=f"page-{reviewer_id}", expected_version=seen)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(send_review, browsers))
    codes = sorted(response.status_code for response in responses)
    assert codes == [200, 409], [response.text for response in responses]
    conflict = next(response for response in responses if response.status_code == 409)
    assert conflict.json()["error"]["code"] == "VERSION_CONFLICT"
    reviews = evidence_store.load_record(evidence_id)["reviews"]
    assert len(reviews) == 1, "成功的那一筆有存下來，被擋下的沒有"


def test_two_supervisors_without_version_are_both_kept(evidence_id):
    """沒帶 expected_version 的兩個覆核同時送出：兩個都成功，兩筆都留在稽核歷史裡。"""
    browsers = {"supervisor_a": login("supervisor_a"), "supervisor_b": login("supervisor_b")}
    start = threading.Barrier(2)

    def send_review(reviewer_id):
        start.wait()
        return send(browsers[reviewer_id], evidence_id, "confirm", reviewer_id=reviewer_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(send_review, browsers))
    assert [response.status_code for response in responses] == [200, 200]
    assert len(evidence_store.load_record(evidence_id)["reviews"]) == 2


def test_lock_can_be_entered_again_by_the_same_thread(evidence_id):
    """鎖住之後，同一個執行緒裡呼叫 add_review（它自己也會上鎖）不會自己等自己。"""
    with evidence_store.locked(evidence_id):
        save_review(evidence_id, 1)
    assert len(evidence_store.load_record(evidence_id)["reviews"]) == 1


def test_waiting_too_long_for_the_lock_is_reported(evidence_id, monkeypatch):
    monkeypatch.setattr(evidence_store, "LOCK_TIMEOUT_SECONDS", 0.1)
    holding, release = threading.Event(), threading.Event()

    def hold():
        with evidence_store.locked(evidence_id):
            holding.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    holding.wait(5)
    try:
        with pytest.raises(evidence_store.RecordBusy):
            save_review(evidence_id, 1)
    finally:
        release.set()
        holder.join()
