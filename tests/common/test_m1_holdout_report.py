"""
M1 鎖定測試（holdout 25 筆）的正式分數｜測試（docs/01 第 9 節：門檻以 25 組 holdout 計算；組長 2026-10-10 在正式 Mac 執行）

- 結果檔在 app/modules/intake/evaluation/，檔名 *_rule_holdout.json：只有 holdout、25 筆、全部是核對過的案件、記著 git commit
- 同一台 Mac 連跑兩次，除了處理時間以外結果一模一樣（可重現）
- REPORT.md 的「鎖定測試」一節要照結果檔填：主要數字、沒達門檻的要寫清楚，不能還寫「等組長評分」

不需要資料庫。
    pytest tests/common/test_m1_holdout_report.py -q
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVALUATION = ROOT / "app/modules/intake/evaluation"
REPORT = ROOT / "app/modules/intake/REPORT.md"


def holdout_files():
    return sorted(EVALUATION.glob("*_rule_holdout.json"))


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_holdout_results_are_committed_and_reproducible():
    """兩份正式結果檔都在；只讀 holdout、25 筆、核對過；兩次除了時間外一樣。"""
    files = holdout_files()
    assert len(files) == 2, "組長 10/10 連跑兩次，兩份都要在"
    first, second = (load(path) for path in files)
    for result in (first, second):
        assert result["splits"] == ["holdout"] and result["cases"] == 25 and result["reviewed_only"] is True
        assert result["versions"]["git_commit"] == "7cc3674" and result["versions"]["rule"] == "rule-v1"
    strip = lambda result: {k: v for k, v in result["metrics"].items() if k != "latency_ms"}
    assert strip(first) == strip(second) and first["per_case"] == second["per_case"]


def report_section():
    text = REPORT.read_text(encoding="utf-8")
    start = text.index("## 鎖定測試（holdout 25 筆）")
    return text[start:]


def test_report_states_the_locked_test_numbers_honestly():
    """REPORT 的鎖定測試一節照結果檔填：主要數字都在、未達門檻寫明，不能還是「等組長評分」。"""
    section = report_section()
    metrics = load(holdout_files()[0])["metrics"]
    assert "等組長" not in section
    for number in (f"{metrics['macro_f1']:.3f}", f"{metrics['unsupported_fill_rate'] * 100:.1f}%",
                   f"{metrics['submit_completeness'] * 100:.0f}%", f"{metrics['followup']['reduction'] * 100:.0f}%"):
        assert number in section, f"REPORT 少了 {number}"
    assert section.count("未達") >= 3, "三個沒達門檻的指標都要寫「未達」"
    assert "7cc3674" in section and "2026-10-10" in section
    assert re.search(r"impact_level|影響程度", section) and re.search(r"observed_at|開始時間", section)
