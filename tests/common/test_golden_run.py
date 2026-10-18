"""
Golden Case 完整流程工具（app/common/golden_run.py）｜測試

真的跑一次要開資料庫、建 M4 正式索引、開 Ollama，只在正式 Mac 跑（結果在 reports/golden_case/）；
這裡只測保護：沒設定資料庫、或指到展示資料庫 rtu_platform，就不跑（不會在展示資料庫留下測試案件）。
同一條流程的自動檢查版本是 tests/e2e/test_golden_case_flow.py。
"""

import json
from pathlib import Path

from app.common import golden_run

ROOT = Path(__file__).resolve().parents[2]


def test_refuses_without_a_database(monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert golden_run.main([]) == 1
    assert "DATABASE_URL" in capsys.readouterr().err


def test_refuses_the_demo_database(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://rtu:pw@127.0.0.1:5432/rtu_platform")
    assert golden_run.main([]) == 1
    assert "展示資料庫" in capsys.readouterr().err


def test_saved_mac_runs_passed_every_check():
    """提交進 repo 的正式 Mac 結果：每一份都寫明 commit、索引、模型，而且每一項檢查都通過（沒過的不能假裝通過）。
    連跑的結果（runs）每一次都要算：一次沒過，整份就是沒過。"""
    reports = sorted((ROOT / "reports" / "golden_case").glob("*.json"))
    assert reports, "至少要有一份正式 Mac 的結果"
    for path in reports:
        report = json.loads(path.read_text(encoding="utf-8"))
        assert report["git_commit"] and report["index_version"] and report["llm"]["digest"], path.name
        runs = report.get("runs") or [report]
        for run in runs:
            assert run["passed"] == (all(check["passed"] for check in run["checks"]) and not run.get("error")), path.name
        assert report["passed"] == all(run["passed"] for run in runs), path.name
        assert report["passed"], f"{path.name} 有沒過的項目"


# ---------- 斷網連跑（docs/09：正式 Mac 斷網連跑 10 次 Golden Case，沒有外部依賴） ----------

def test_external_network_check(monkeypatch):
    """每次跑之前、之後都試連外面（DNS 和 1.1.1.1:443）：都連不上算斷網，連得上任何一個就算有網路。"""
    def refuse(*args, **kwargs):
        raise OSError("network is unreachable")

    monkeypatch.setattr(golden_run.socket, "getaddrinfo", refuse)
    monkeypatch.setattr(golden_run.socket, "create_connection", refuse)
    assert golden_run.external_network() == "offline"

    class Connected:
        def close(self):
            pass

    monkeypatch.setattr(golden_run.socket, "create_connection", lambda *args, **kwargs: Connected())
    assert golden_run.external_network() == "online"


def test_repeat_options():
    args = golden_run.parse_args(["--repeat", "10", "--start-delay", "180", "--require-offline"])
    assert (args.repeat, args.start_delay, args.require_offline) == (10, 180, True)
    default = golden_run.parse_args([])
    assert (default.repeat, default.start_delay, default.require_offline) == (1, 0, False)


def test_require_offline_fails_a_run_that_had_network():
    """要求斷網時，跑的前後只要連得上外面，這次就算沒過（才能證明真的是斷網跑的）。"""
    run = golden_run.Run()
    golden_run.check_network(run, "online", "offline", require_offline=True)
    assert [check["passed"] for check in run.checks] == [False]
    run = golden_run.Run()
    golden_run.check_network(run, "offline", "offline", require_offline=True)
    assert [check["passed"] for check in run.checks] == [True]
    run = golden_run.Run()
    golden_run.check_network(run, "online", "online", require_offline=False)
    assert run.checks == []


EXPECTED_PHOTO = {"alarm_code": "E23", "readings": {"SAT": 13.9, "OAD": 100, "RAT": 20.2},
                  "reading_units": {"SAT": "C", "OAD": "%", "RAT": "C"}, "full_text_contains": ["STATUS FAULT"]}


def test_photo_checks_split_structured_values_and_full_text():
    """步驟 3 的辨識分兩項檢查：警報碼和三個讀數（結構化欄位，連單位）、全文有 STATUS FAULT（大小寫、空白不同也算有）。"""
    expected = EXPECTED_PHOTO
    right = {"alarm_code": "E23", "readings": [{"name": "SAT", "value": 13.9, "unit": "C"},
                                               {"name": "OAD", "value": 100, "unit": "%"},
                                               {"name": "RAT", "value": 20.2, "unit": "C"}],
             "recognized_text": "ALARM E23\nRAT 20.2 C status   fault"}
    results = {name: ok for name, ok, _ in golden_run.photo_checks(expected, right)}
    assert list(results.values()) == [True, True] and len(results) == 2

    no_text = {**right, "recognized_text": "ALARM E23\nRAT 20.2 C"}
    assert [ok for _, ok, _ in golden_run.photo_checks(expected, no_text)] == [True, False]

    wrong_value = {**right, "readings": right["readings"][:2]}
    assert [ok for _, ok, _ in golden_run.photo_checks(expected, wrong_value)] == [False, True]


def test_photo_readings_are_compared_with_units():
    """閔暄 10/16（#105）建議：讀數連單位一起比；數值對、單位錯也不算讀對。"""
    readings = [{"name": "SAT", "value": 13.9, "unit": "C"}, {"name": "OAD", "value": 100, "unit": "C"},
                {"name": "RAT", "value": 20.2, "unit": "C"}]
    ocr = {"alarm_code": "E23", "readings": readings, "recognized_text": "STATUS FAULT"}
    (name, ok, detail), _ = golden_run.photo_checks(EXPECTED_PHOTO, ocr)
    assert not ok and ("OAD", 100, "C") in detail["讀到"]["readings"], "OAD 的單位應該是 %"
    assert "單位" in name


def test_ocr_detail_calls_the_api_status_processing_status():
    """API 回應的 status 是處理狀態（success／needs_review／error），不是面板上的 STATUS FAULT：檢查細節標成「處理狀態」。"""
    detail = golden_run.ocr_detail({"讀到": {}}, {"status": "needs_review", "model_version": "m-v1"})
    assert detail["處理狀態"] == "needs_review" and detail["model_version"] == "m-v1" and "status" not in detail


class _Response:
    """假的回應：body 是 None 時當成網頁（json() 會失敗），跟 TestClient 拿到 HTML 一樣。"""

    def __init__(self, status_code, body=None):
        self.status_code, self._body = status_code, body

    def json(self):
        if self._body is None:
            raise ValueError("不是 JSON")
        return self._body


def test_timed_records_request_and_trace_ids():
    """docs/08 G4 E2E 報告要列 trace ID：成功回應記 request_id，錯誤回應另有 trace_id；整合頁是網頁，兩個都是 None。"""
    run = golden_run.Run()
    run.timed(1, "M1 建立案件", lambda: _Response(201, {"request_id": "req-1", "status": "success"}))
    run.timed(7, "M5 approve", lambda: _Response(409, {"request_id": "req-2", "trace_id": "tr-2", "status": "error"}))
    run.timed(9, "整合頁", lambda: _Response(200))
    assert [(s["request_id"], s["trace_id"]) for s in run.steps] == [("req-1", None), ("req-2", "tr-2"), (None, None)]
    assert [s["status_code"] for s in run.steps] == [201, 409, 200]
