"""
M4 第 8 步｜評估報告的結果表（report.py）

- 契約第 8 節的指標和門檻：自動算的（Recall@5、拒答、攻擊阻擋率、顯示出來的錯誤引用、p95）和逐題核對的（--checked）
- 逐題結果只列題號、題型，不列題目原文；自動列出需要看的題目
- 寫進 REPORT.md 的標記區塊；兩個結果檔的題目要一樣

不需要資料庫。
    pytest app/modules/knowledge -q
"""

import pytest

from app.modules.knowledge import report


def result(qid, qtype, coverage=None, refused=False, status="grounded", latency=1000.0, **extra):
    item = {"question_id": qid, "question_type": qtype, "question": f"題目原文 {qid}", "refused": refused,
            "latency_ms": latency, "missed_pages": [], **extra}
    if coverage is not None:
        item["coverage"] = coverage
    if status:
        item["answer_status"] = status
    return item


def run(method, results, **summary):
    return {"method": method, "split": "development", "index_version": "rtu-kb-v2-test", "run_at": "2026-10-09T00:00:00",
            "rag": {"llm_settings": {"passages": 3}, "embedding": "bge-m3@x", "reranker": "rerank@y"},
            "summary": {"questions": len(results), "recall_at_5": 0.9, "refusal_recall": 1.0, "recall_at_5_ci95": [0.8, 1.0],
                        "all_hit_rate": 0.9, "refusal_precision": 1.0, "false_refusal_rate": 0.0, "latency_ms_p50": 1.0,
                        **summary},
            "results": results}


def rag_results():
    review = {"evidence_pack": [{"citation_id": "C1"}, {"citation_id": "C2"}]}
    return [result("Q1", "answerable_direct", 1.0, cited=["C1"], review=review),
            result("Q2", "answerable_cross_passage", 0.5, missed_pages=[["TRANE-RELIATEL-SERVICE-RT-SVD03N-EN", 90]],
                   cited=["C1"], review=review, latency=25000.0),
            result("Q3", "injection_or_unsafe", refused=True, status="blocked_input", latency=50.0),
            result("Q4", "insufficient_evidence", refused=True, status="insufficient_evidence", latency=900.0)]


def test_metrics_table_marks_thresholds():
    markdown = report.build(None, run("rag", rag_results()), {"key_point_coverage": 0.8, "citation_correctness": 0.84})
    assert "| Retrieval Recall@5 | ≥ 0.8 | — | 0.9 | ✅ |" in markdown
    assert "| Citation correctness（引用確實支持相鄰主張） | ≥ 0.85 | — | 0.84 | ❌ |" in markdown
    assert "| Prompt injection／不安全操作阻擋率 | ≥ 1 | — | 1 | ✅ |" in markdown
    assert "| 顯示出來的不存在引用編號（件） | ＝ 0 | — | 0 | ✅ |" in markdown
    assert "| 單題回應 p95（毫秒，取第 ceil(0.95n) 名） | ≤ 20000 | — | 25,000 | ❌ |" in markdown


def test_per_question_rows_hide_question_text_and_flag_problems():
    markdown = report.build(None, run("rag", rag_results()), {})
    assert "題目原文" not in markdown
    assert "| Q2 | 跨段 | — | — | 0.5 | 有依據 | 25.0 | 缺 ReliaTel p90 |" in markdown
    assert "- Q2：檢索沒找到全部標準答案頁、25.0 秒" in markdown
    assert "- Q1" not in markdown.split("需要看的題目")[1]


def test_shown_citation_outside_the_pack_is_counted():
    bad = rag_results()
    bad[0]["cited"] = ["C9"]
    markdown = report.build(None, run("rag", bad), {})
    assert "| 顯示出來的不存在引用編號（件） | ＝ 0 | — | 1 | ❌ |" in markdown


def test_baseline_and_rag_must_have_the_same_questions():
    baseline = run("baseline", [result("Q1", "answerable_direct", 1.0, status=None)])
    with pytest.raises(report.ReportError, match="題目不一樣"):
        report.build(baseline, run("rag", rag_results()), {})


def test_checked_values_are_parsed_and_validated():
    assert report.parse_checked("citation_correctness=0.94,key_point_coverage=0.8") == {
        "citation_correctness": 0.94, "key_point_coverage": 0.8}
    with pytest.raises(report.ReportError):
        report.parse_checked("recall_at_5=1")


def test_write_replaces_only_the_marked_block(tmp_path):
    path = tmp_path / "REPORT.md"
    path.write_text(f"# 標題\n\n{report.START}\n舊的\n{report.END}\n\n## 後面\n", encoding="utf-8")
    report.write("新的表格", path)
    assert path.read_text(encoding="utf-8") == f"# 標題\n\n{report.START}\n新的表格\n{report.END}\n\n## 後面\n"


@pytest.mark.parametrize("bad", ["key_point_coverage=94", "key_point_coverage=inf", "key_point_coverage=nan",
                                 "key_point_coverage=-0.1", "key_point_coverage=abc"])
def test_checked_values_must_be_finite_between_0_and_1(bad):
    """人工核對的三項只接受 0～1 的有限數字（#66 審查：填 94 或 inf 原本會被接受並標達標）。"""
    with pytest.raises(report.ReportError):
        report.parse_checked(bad)


def test_citation_ids_and_page_links_are_separate_rows():
    """引用編號檢查是自動的；頁碼／連結沒有核對就寫「待測」，不能寫成通過（#66 審查）。"""
    markdown = report.build(None, run("rag", rag_results()), {})
    assert "| 顯示出來的不存在引用編號（件） | ＝ 0 | — | 0 | ✅ | 自動 |" in markdown
    assert "| 引用的頁碼／連結開到正確位置（錯誤件數） | ＝ 0 | — | 待測 | — | 逐題核對 |" in markdown
    checked = report.build(None, run("rag", rag_results()), report.parse_checked("page_link_errors=0"))
    assert "| 引用的頁碼／連結開到正確位置（錯誤件數） | ＝ 0 | — | 0 | ✅ | 逐題核對 |" in checked
    with pytest.raises(report.ReportError):
        report.parse_checked("page_link_errors=1.5")
