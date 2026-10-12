"""
M4 第 8 步｜核對畫面顯示的引用頁碼和連結（check_citation_links.py）

只核對真的顯示在畫面上的句子；同一題同一個引用編號算一筆；頁碼看 PDF 那一頁的字涵蓋多少段落。
不需要 PDF 和資料庫（真的核對要在有 PDF、poppler、資料庫的電腦上跑指令）。
    pytest app/modules/knowledge -q
"""

from app.modules.knowledge import check_citation_links as links


def passage(citation_id, page):
    return {"citation_id": citation_id, "chunk_id": f"DOC-p{page:03d}-c01", "document_id": "DOC", "page": page,
            "section": "S", "text": "x"}


RUN = {"method": "rag", "index_version": "rtu-kb-v2-test", "split": "development", "results": [
    {"question_id": "Q1", "answer_status": "grounded", "cited": ["C1", "C2"], "review": {"answer_sentences": [
        {"sentence": "a [C1]", "shown": True, "citation_ids": ["C1"], "cited_passages": [passage("C1", 10)]},
        {"sentence": "b [C1][C2]", "shown": True, "citation_ids": ["C1", "C2"],
         "cited_passages": [passage("C1", 10), passage("C2", 11)]},
        {"sentence": "拿掉的句子 [C3]", "shown": False, "citation_ids": ["C3"], "cited_passages": [passage("C3", 12)]}]}},
    {"question_id": "Q2", "answer_status": "insufficient_evidence", "cited": [],
     "review": {"answer_sentences": []}},
]}


def test_only_displayed_sentences_are_checked_once_per_citation():
    found = links.displayed_citations(RUN)
    assert [(item["question_id"], item["citation_id"], item["page"]) for item in found] == [("Q1", "C1", 10), ("Q1", "C2", 11)]


def test_overlap_counts_words_of_the_passage_found_on_the_page():
    chunk = "Emergency Stop Input LTB 5 and 6: the unit will not run"
    assert links.overlap(chunk, "... EMERGENCY stop input, LTB 5 and 6 - the unit will not run ...") == 1.0
    assert links.overlap(chunk, "Compressor protection, dirty filters") == 0.0


def test_markdown_reports_the_error_count():
    rows = [{"question_id": "Q1", "citation_id": "C1", "chunk_id": "DOC-p010-c01", "page": 10, "overlap": 1.0, "problems": []},
            {"question_id": "Q1", "citation_id": "C2", "chunk_id": "DOC-p011-c01", "page": 11, "overlap": 0.4,
             "problems": ["PDF 第 11 頁只找到段落的 40%"]}]
    markdown = links.to_markdown(RUN, rows, "run.json")
    assert "**錯誤 1 件**（page_link_errors=1）" in markdown and "✗ PDF 第 11 頁只找到段落的 40%" in markdown


# ---------- 資料不完整或拿錯結果檔：要回「未完成」，不能產生 0 錯誤的通過表（#89 審查） ----------

import copy
import json

import pytest


def ai_run(results):
    return {"method": "rag", "index_version": "rtu-kb-v2-test", "split": "development", "results": results}


def grounded(qid, review):
    item = {"question_id": qid, "answer_status": "grounded", "cited": ["C1"]}
    if review is not None:
        item["review"] = review
    return item


GOOD_REVIEW = {"evidence_pack": [{"citation_id": "C1", "chunk_id": "DOC-p010-c01", "document_id": "DOC", "page": 10}],
               "answer_sentences": [{"sentence": "a [C1]", "shown": True, "citation_ids": ["C1"],
                                     "cited_passages": [passage("C1", 10)]}]}


def test_baseline_result_file_is_rejected():
    baseline = {"method": "baseline", "index_version": "rtu-kb-v1-test", "split": "development",
                "results": [{"question_id": "Q1", "retrieved": []}]}
    with pytest.raises(links.IncompleteRun, match="規則版"):
        links.displayed_citations(baseline)


def test_answer_without_review_is_incomplete():
    with pytest.raises(links.IncompleteRun, match="Q2.*review"):
        links.displayed_citations(ai_run([grounded("Q1", GOOD_REVIEW), grounded("Q2", None)]))


def test_displayed_citation_without_passage_is_incomplete():
    review = copy.deepcopy(GOOD_REVIEW)
    review["answer_sentences"][0]["cited_passages"] = []
    with pytest.raises(links.IncompleteRun, match="Q1.*C1"):
        links.displayed_citations(ai_run([grounded("Q1", review)]))


def test_passage_missing_page_is_incomplete():
    review = copy.deepcopy(GOOD_REVIEW)
    del review["answer_sentences"][0]["cited_passages"][0]["page"]
    with pytest.raises(links.IncompleteRun, match="page"):
        links.displayed_citations(ai_run([grounded("Q1", review)]))


def test_no_citation_at_all_is_incomplete():
    refused = {"question_id": "Q1", "answer_status": "insufficient_evidence", "cited": [],
               "review": {"evidence_pack": [], "answer_sentences": []}}
    with pytest.raises(links.IncompleteRun, match="沒有任何"):
        links.displayed_citations(ai_run([refused]))


def test_complete_ai_result_is_accepted():
    found = links.displayed_citations(ai_run([grounded("Q1", GOOD_REVIEW)]))
    assert [(item["question_id"], item["citation_id"]) for item in found] == [("Q1", "C1")]


@pytest.mark.parametrize("bad", ["baseline", "missing_review"])
def test_command_says_incomplete_and_writes_no_table(tmp_path, monkeypatch, capsys, bad):
    run = ({"method": "baseline", "index_version": "v", "split": "development", "results": []} if bad == "baseline"
           else ai_run([grounded("Q1", None)]))
    path, table = tmp_path / "run.json", tmp_path / "table.md"
    path.write_text(json.dumps(run), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["check_citation_links", str(path), "--write", str(table)])
    assert links.main() == 1
    assert "未完成" in capsys.readouterr().err and not table.exists()
