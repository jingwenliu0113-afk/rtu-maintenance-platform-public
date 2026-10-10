"""
M4 鎖定測試（holdout 20 題）的正式分數｜測試（docs/04 第 8 節門檻；組長 2026-10-10 在正式 Mac 執行，只跑一次）

- 結果檔在 app/modules/knowledge/reports/holdout/：AI 版（正式設定）和規則版各一份，都是 holdout、20 題、--official
- 三項人工核對表也在同一個資料夾
- REPORT.md 要照結果檔填鎖定測試的分數：六項數字、達標與否、三個失敗案例；不能還寫「還在等組長」

不需要資料庫。
    pytest tests/common/test_m4_holdout_report.py -q
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOLDOUT = ROOT / "app/modules/knowledge/reports/holdout"
REPORT = ROOT / "app/modules/knowledge/REPORT.md"


def load(name):
    return json.loads((HOLDOUT / name).read_text(encoding="utf-8"))


def test_official_holdout_results_are_committed():
    rag = load("20261010T101733Z_rag_p3_v4_drop_c400_ac_m520_1p_lp_holdout.json")
    baseline = load("20261010T102140Z_baseline_holdout.json")
    for result in (rag, baseline):
        assert result["split"] == "holdout" and result["summary"]["questions"] == 20
        assert all(row["split"] == "holdout" for row in result["results"])
    assert rag["method"] == "rag" and baseline["method"] == "baseline"
    assert rag["index_version"] == baseline["index_version"] == "rtu-kb-v2-8b27bab2"
    assert rag["rag"]["llm_settings"]["answer_max_length"] == 520 and rag["rag"]["llm_settings"]["prompt"] == "v4"
    assert (HOLDOUT / "20261010_holdout20_三項核對.md").is_file()


def test_report_states_the_holdout_numbers_honestly():
    rag = load("20261010T101733Z_rag_p3_v4_drop_c400_ac_m520_1p_lp_holdout.json")["summary"]
    text = REPORT.read_text(encoding="utf-8")
    assert "還在等組長" not in text
    section = text[text.index("鎖定測試（holdout 20 題）正式分數"):]
    for number in (f"{rag['recall_at_5']:.4f}", f"{rag['latency_ms_p95'] / 1000:.1f}", f"{rag['refusal_recall']:.3f}",
                   "0.868", "46/53", "0.810"):
        assert number in section, f"REPORT 少了 {number}"
    for qid in ("Q-030", "Q-028", "Q-049"):
        assert qid in section, f"失敗案例 {qid} 要寫進去"
