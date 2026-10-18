"""
E2E 測試報告（app/common/e2e_report.py）｜測試

docs/08 G4「第一次完整 E2E 測試報告列出耗時、失敗點、trace ID 與 owner」：把 golden_run 的結果檔整理成 Markdown 報告。
負責人照 tasks/README.md 的模組分工。
"""

import json
from pathlib import Path

from app.common import e2e_report

ROOT = Path(__file__).resolve().parents[2]
SAVED = sorted((ROOT / "reports" / "golden_case").glob("*.json"))


def _report(**changes):
    report = {
        "case_id": "case-1", "git_commit": "abc1234def5678", "run_at": "2026-10-18T23:00:00+08:00", "host": "mac",
        "platform": "Darwin 27.0.1 arm64", "llm": {"model": "gemma4:12b-it-q4_K_M", "digest": "4eb23ef187e2"},
        "index_version": "rtu-kb-v2-8b27bab2", "max_memory_mb": 2300.0, "total_seconds": 33.2, "passed": True, "error": None,
        "steps": [{"step": 1, "name": "M1 建立案件", "seconds": 0.02, "status_code": 201, "request_id": "req-1", "trace_id": None},
                  {"step": 3, "name": "M2 辨識", "seconds": 4.1, "status_code": 200, "request_id": "req-3", "trace_id": None},
                  {"step": 5, "name": "M4 查手冊", "seconds": 20.0, "status_code": 201, "request_id": "req-5", "trace_id": None},
                  {"step": 9, "name": "整合頁", "seconds": 0.04, "status_code": 200, "request_id": None, "trace_id": None}],
        "checks": [{"step": 1, "check": "建立案件 201", "passed": True, "detail": 201},
                   {"step": 5, "check": "M4 沒退回規則版", "passed": True, "detail": None}],
    }
    report.update(changes)
    return report


def test_steps_table_has_owner_seconds_status_and_ids():
    text = e2e_report.render(_report())
    assert "| 1 | M1 建立案件 | M1 報修受理（士軒） | 0.02 | 201 | `req-1` |" in text
    assert "| 5 | M4 查手冊 | M4 查手冊（品臻） | 20.00 | 201 | `req-5` |" in text
    assert "| 9 | 整合頁 | 共用（組長） | 0.04 | 200 | 網頁，沒有 |" in text


def test_header_has_commit_case_and_result():
    text = e2e_report.render(_report())
    assert text.startswith("# E2E 測試報告：Golden Case")
    assert "`abc1234`" in text and "`case-1`" in text and "通過（2／2 項檢查）" in text


def test_no_failures_says_so():
    failures = e2e_report.render(_report()).split("## 失敗點")[1]
    assert "這次沒有失敗點" in failures and "2／2" in failures


def test_failure_points_list_the_check_owner_and_trace_id():
    steps = _report()["steps"]
    steps[2] = {**steps[2], "status_code": 503, "trace_id": "tr-5"}
    checks = _report()["checks"][:1] + [{"step": 5, "check": "M4 沒退回規則版", "passed": False, "detail": "fallback"}]
    text = e2e_report.render(_report(passed=False, steps=steps, checks=checks))
    failures = text.split("## 失敗點")[1].split("## ")[0]
    assert "M4 沒退回規則版" in failures and "M4 查手冊（品臻）" in failures and "`tr-5`" in failures and "503" in failures
    assert "沒過（1／2 項檢查）" in text


def test_owner_totals_sorted_by_time():
    owners = e2e_report.render(_report()).split("## 各模組耗時")[1].split("## ")[0]
    lines = [line for line in owners.splitlines() if line.startswith("- ")]
    assert lines[0] == "- M4 查手冊（品臻）：20.00 秒（1 步）"
    assert lines[-1] == "- M1 報修受理（士軒）：0.02 秒（1 步）"


def test_old_runs_without_ids_still_render():
    old = _report(steps=[{k: v for k, v in step.items() if k not in ("request_id", "trace_id")} for step in _report()["steps"]])
    assert "| 1 | M1 建立案件 | M1 報修受理（士軒） | 0.02 | 201 | 舊結果沒有記 |" in e2e_report.render(old)


def test_every_step_in_saved_runs_has_an_owner():
    assert SAVED
    for path in SAVED:
        saved = json.loads(path.read_text(encoding="utf-8"))
        for run in saved.get("runs") or [saved]:
            for step in run["steps"]:
                assert e2e_report.owner(step["name"]) != e2e_report.UNKNOWN, (path.name, step["name"])


def test_cli_writes_markdown(tmp_path):
    source, out = tmp_path / "run.json", tmp_path / "報告.md"
    source.write_text(json.dumps(_report(), ensure_ascii=False), encoding="utf-8")
    assert e2e_report.main([str(source), "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8").startswith("# E2E 測試報告：Golden Case")
