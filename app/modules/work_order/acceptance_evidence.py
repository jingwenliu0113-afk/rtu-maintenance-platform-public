"""
M5 鎖定驗收：跑現有的情境測試時，逐案存下證據（pytest 外掛；組長 10/14）

模型故障 1 案、安全 10 案沿用現有的情境測試（tests/test_scenarios.py），防重送 6 案和 API 契約測試另外列證據。
這個外掛不改測試、不改預期答案，只在旁邊記錄：
- 每一個 API 請求：誰（登入的帳號或系統身分）、方法、網址、Idempotency-Key、送出的內容、狀態碼、回應、花多久，
  以及送完之後資料庫裡案件和工單的狀態與版本。
- 測試結束時資料庫裡的案件、工單、決策建議、稽核紀錄（測試資料庫每個測試開始前會清空，所以就是這一案的資料）。
- 測試結果（通過、失敗、跳過、出錯）和失敗原因；模型故障那案註明故障注入的範圍。
- 每一案開始時先寫一個「開始了」（outcome=started）的證據檔，做完再換成結果：中途當掉時，續跑看得出哪些做完了、
  哪些開始了沒做完（記中斷、不重跑）、哪些還沒開始（組長 10/14 審 #101）。
- pytest 快結束時，把這一批（--m5-batch）當時的結束代碼寫進批次紀錄 _batches.jsonl（session_finished，只當參考：
  之後還可能出錯，最後退出碼不一定一樣）；每一案的證據也標上是哪一批跑的。
- 這個檔案也是「啟動 pytest 的小程式」（python -m app.modules.work_order.acceptance_evidence …）：pytest 完全結束、
  拿到真正的最終退出碼後，馬上寫進批次紀錄（exit），再用同一個碼結束；驗收工具還沒記到整批結果就中斷，
  續跑也拿得到真正的退出碼（組長 10/15 重審 #101）。

用法（acceptance.run_existing_tests 會這樣叫）：
    pytest app/modules/work_order/tests/test_scenarios.py::… -p app.modules.work_order.acceptance_evidence --m5-evidence=<資料夾>
每一案存成 <資料夾>/<情境編號>.json（不是情境測試的存成 <測試名稱>.json）。只連 _test 結尾的資料庫，不碰正式資料。
"""

import base64
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from psycopg.conninfo import conninfo_to_dict

FAULT_INJECTION = {
    "model_unavailable": (
        "故障注入範圍：只在這一個測試的行程裡，用 fake_model 把 M5 呼叫模型的入口（agent.ask_model）換成一律丟出 "
        "LLMUnavailable（code=LLM_UNAVAILABLE），模擬「模型服務沒有回應」。沒有關掉 Ollama，也沒有碰網路、資料庫、"
        "M1／M3／M4：上游是情境測試用 compare.upstream_for 產生的合成紀錄（登記在 upstream 的記憶體登記表），"
        "M1 的步驟用直接設定案件狀態模擬。檢查的是 M5 會不會改用固定模板、標示降級、主管照樣要核准。"),
}
NO_FAULT = ("沒有注入故障。所有 M5 測試預設模型不能用（conftest 的 model_unavailable_by_default），"
            "這類情境不呼叫模型；上游是合成紀錄，M1 的步驟用直接設定案件狀態模擬。")

BATCHES = "_batches.jsonl"   # 批次紀錄（驗收工具和這個外掛都寫）
_STATE: dict[str, Any] = {"current": None, "folder": None, "batch": None}
_LOCK = threading.Lock()


def pytest_addoption(parser):
    parser.addoption("--m5-evidence", default=None, help="M5 鎖定驗收：每一案的證據存到這個資料夾")
    parser.addoption("--m5-batch", default=None, help="M5 鎖定驗收：這一批的編號（結束時把結束代碼記進批次紀錄）")


def pytest_configure(config):
    folder = config.getoption("--m5-evidence")
    if not folder:
        return
    _STATE["folder"] = Path(folder)
    _STATE["folder"].mkdir(parents=True, exist_ok=True)
    _STATE["batch"] = config.getoption("--m5-batch")
    from starlette.testclient import TestClient
    if not getattr(TestClient.request, "_m5_evidence", False):
        TestClient.request = _recording(TestClient.request)


def _test_database() -> bool:
    """現在連的是測試資料庫（_test 結尾）才查；不是就不查（不碰正式資料）。"""
    from app.common import db
    try:
        return conninfo_to_dict(db.database_url() or "").get("dbname", "").endswith("_test")
    except Exception:
        return False


def _json(response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _actor(client) -> str | None:
    """這個請求是誰送的：測試用的系統身分（dependency override），或 Demo 登入的帳號（session cookie）。"""
    from app.common.auth import SESSION_COOKIE, current_actor
    override = (getattr(client.app, "dependency_overrides", None) or {}).get(current_actor)
    if override is not None:
        try:
            return override().actor_id
        except Exception:
            return None
    cookie = client.cookies.get(SESSION_COOKIE)
    if not cookie:
        return None
    try:
        payload = cookie.split(".")[0]
        return json.loads(base64.b64decode(payload + "=" * (-len(payload) % 4))).get("actor_id")
    except (ValueError, UnicodeDecodeError):
        return None


def _states() -> dict[str, Any] | None:
    """送完請求之後，資料庫裡案件和工單的狀態與版本。"""
    if not _test_database():
        return None
    from app.common import db
    with db.connect() as conn:
        cases = conn.execute("SELECT case_id::text, state, version FROM cases ORDER BY created_at").fetchall()
        orders = conn.execute("SELECT work_order_id::text, case_id::text, version FROM work_orders ORDER BY created_at").fetchall()
    return {"cases": [{"case_id": row[0], "state": row[1], "version": row[2]} for row in cases],
            "work_orders": [{"work_order_id": row[0], "case_id": row[1], "version": row[2]} for row in orders]}


def _recording(original):
    def request(self, method, url, *args, **kwargs):
        started = time.perf_counter()
        response = original(self, method, url, *args, **kwargs)
        elapsed = round((time.perf_counter() - started) * 1000, 3)
        current = _STATE["current"]
        if current is not None:
            headers = kwargs.get("headers") or {}
            call = {"method": str(method).upper(), "path": re.sub(r"^https?://[^/]+", "", str(url)),
                    "actor": _actor(self), "idempotency_key": headers.get("Idempotency-Key"),
                    "body": kwargs.get("json"), "status": response.status_code, "response": _json(response),
                    "ms": elapsed, "states_after": _states()}
            with _LOCK:
                current["requests"].append(call)
        return response
    request._m5_evidence = True
    return request


def _final_snapshot() -> dict[str, Any] | None:
    """測試結束時資料庫裡這一案的資料：案件、工單、決策建議、稽核紀錄。"""
    if not _test_database():
        return None
    from app.common import audit, db
    with db.connect() as conn:
        cases = conn.execute("SELECT case_id::text, state, reporter_id, version FROM cases ORDER BY created_at").fetchall()
        orders = conn.execute("SELECT work_order_id::text, case_id::text, version, created_by, data FROM work_orders "
                              "ORDER BY created_at").fetchall()
        suggestions = conn.execute("SELECT decision_suggestion_id::text, case_id::text, model_version, data "
                                   "FROM decision_suggestions ORDER BY created_at").fetchall()
    events = [event for row in cases for event in audit.list_for_case(row[0])]
    return {
        "cases": [{"case_id": row[0], "state": row[1], "reporter_id": row[2], "version": row[3]} for row in cases],
        "work_orders": [{"work_order_id": row[0], "case_id": row[1], "version": row[2], "created_by": row[3],
                         "origin": row[4].get("origin"), "warning_codes": row[4].get("warning_codes"),
                         "case_state": row[4].get("case_state"), "data": row[4]} for row in orders],
        "decision_suggestions": [{"decision_suggestion_id": row[0], "case_id": row[1], "model_version": row[2],
                                  "method": row[3].get("method"), "fallback_used": row[3].get("fallback_used"),
                                  "warning_codes": row[3].get("warning_codes"),
                                  "agent_trace": row[3].get("agent_trace")} for row in suggestions],
        "audit_events": events,
    }


def evidence_name(nodeid: str, scenario_id: str | None) -> str:
    """證據檔的名稱：情境測試用情境編號，其他用測試名稱（換掉不能當檔名的字）。"""
    return scenario_id or re.sub(r"[^\w.-]+", "_", nodeid)


def _write(current: dict[str, Any], path: Path) -> None:
    path.write_text(json.dumps(current, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def _scenario(item) -> dict[str, Any] | None:
    callspec = getattr(item, "callspec", None)
    scenario = callspec.params.get("scenario") if callspec else None
    return scenario if isinstance(scenario, dict) else None


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    if _STATE["folder"] is None:
        yield
        return
    scenario = _scenario(item)
    _STATE["current"] = {"nodeid": item.nodeid, "scenario_id": scenario["scenario_id"] if scenario else None,
                         "scenario_type": scenario.get("scenario_type") if scenario else None,
                         "batch": _STATE.get("batch"), "requests": [], "phases": {}, "final": None}
    path = _STATE["folder"] / f"{evidence_name(item.nodeid, _STATE['current']['scenario_id'])}.json"
    _write({"nodeid": item.nodeid, "scenario_id": _STATE["current"]["scenario_id"], "batch": _STATE.get("batch"),
            "outcome": "started"}, path)
    yield
    current, _STATE["current"] = _STATE["current"], None
    phases = current.pop("phases")
    outcome = "passed"
    for phase in ("setup", "call", "teardown"):
        result = phases.get(phase)
        if result is None:
            continue
        if result["outcome"] == "failed":
            outcome = "failed" if phase == "call" else "error"
            current["failure"] = result["longrepr"]
            break
        if result["outcome"] == "skipped":
            outcome = "skipped"
            current["failure"] = result["longrepr"]
            break
    current["outcome"] = outcome
    if scenario:
        current["fault_injection"] = FAULT_INJECTION.get(scenario.get("condition"), NO_FAULT)
    _write(current, path)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    current = _STATE["current"]
    if current is None:
        return
    report = outcome.get_result()
    current["phases"][report.when] = {"outcome": report.outcome,
                                      "longrepr": str(report.longrepr)[-4000:] if report.longrepr else None}


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item, nextitem):
    current = _STATE["current"]
    if current is not None:
        try:   # 在測試的 fixture 收掉之前（資料庫還是這個測試的資料）
            current["final"] = _final_snapshot()
        except Exception as error:   # 證據沒存到也要看得出來，不影響測試本身
            current["final"] = {"error": f"{type(error).__name__}: {error}"}
    yield


def _append_batch(folder: Path, record: dict[str, Any]) -> None:
    with (folder / BATCHES).open("a", encoding="utf-8") as batches:
        batches.write(json.dumps(record, ensure_ascii=False) + "\n")
        batches.flush()
        os.fsync(batches.fileno())


def pytest_sessionfinish(session, exitstatus):
    """pytest 快結束了：把這一批當時的結束代碼記進批次紀錄（只當參考；最終退出碼由 main 記）。"""
    if _STATE["folder"] is None or not _STATE.get("batch"):
        return
    _append_batch(_STATE["folder"], {"kind": "session_finished", "batch": _STATE["batch"], "exit_code": int(exitstatus),
                                     "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})


def _option(argv: list[str], name: str) -> str | None:
    return next((item.split("=", 1)[1] for item in argv if item.startswith(name + "=")), None)


def main(argv: list[str] | None = None) -> None:
    """
    啟動 pytest 的小程式：跑 pytest（參數原樣交給它），完全結束後把真正的最終退出碼寫進批次紀錄（exit，落到磁碟），
    再用同一個碼結束。pytest 自己當掉算 3（內部錯誤）。被強制中斷就什麼都不記（續跑時照「沒記到」處理）。
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    folder, batch = _option(argv, "--m5-evidence"), _option(argv, "--m5-batch")
    error = None
    try:
        code = int(pytest.main(argv))
    except Exception as crash:   # pytest 自己當掉
        code, error = 3, f"{type(crash).__name__}: {crash}"
    if folder and batch:
        Path(folder).mkdir(parents=True, exist_ok=True)
        _append_batch(Path(folder), {"kind": "exit", "batch": batch, "exit_code": code, "error": error,
                                     "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
    raise SystemExit(code)


if __name__ == "__main__":
    main()
