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
    assert golden_run.main() == 1
    assert "DATABASE_URL" in capsys.readouterr().err


def test_refuses_the_demo_database(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://rtu:pw@127.0.0.1:5432/rtu_platform")
    assert golden_run.main() == 1
    assert "展示資料庫" in capsys.readouterr().err


def test_saved_mac_runs_passed_every_check():
    """提交進 repo 的正式 Mac 結果：每一份都寫明 commit、索引、模型，而且 22 項檢查都通過（沒過的不能假裝通過）。"""
    reports = sorted((ROOT / "reports" / "golden_case").glob("*.json"))
    assert reports, "至少要有一份正式 Mac 的結果"
    for path in reports:
        report = json.loads(path.read_text(encoding="utf-8"))
        assert report["git_commit"] and report["index_version"] and report["llm"]["digest"], path.name
        assert report["passed"] == all(check["passed"] for check in report["checks"]), path.name
        assert report["passed"], f"{path.name} 有沒過的項目"
