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


RUN = {"index_version": "rtu-kb-v2-test", "split": "development", "results": [
    {"question_id": "Q1", "review": {"answer_sentences": [
        {"sentence": "a [C1]", "shown": True, "cited_passages": [passage("C1", 10)]},
        {"sentence": "b [C1][C2]", "shown": True, "cited_passages": [passage("C1", 10), passage("C2", 11)]},
        {"sentence": "拿掉的句子 [C3]", "shown": False, "cited_passages": [passage("C3", 12)]}]}},
    {"question_id": "Q2", "review": {"answer_sentences": []}},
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
