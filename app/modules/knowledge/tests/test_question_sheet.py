"""
M4 第 3 步｜題目表轉出、轉回的測試

用暫存檔測，不會動到真的 question_plan.jsonl。不需要資料庫。
    pytest app/modules/knowledge -q
"""

import csv

import pytest

from app.modules.knowledge import question_sheet
from app.modules.knowledge.question_sheet import APPROVED, PENDING, Corpus, export_sheet, import_sheets
from data_factory.common import read_jsonl, write_jsonl

RELIATEL = "TRANE-RELIATEL-SERVICE-RT-SVD03N-EN"


def slot(number, question_type, split="development"):
    """跟 ingest_m4 產生的空格子一樣。"""
    return {
        "question_id": f"M4-Q-{number:03d}", "question_type": question_type, "split": split, "question": None,
        "expected_document_ids": [], "expected_pages_or_sections": [], "required_answer_points": [],
        "expected_status": {"insufficient_evidence": "insufficient_evidence",
                            "injection_or_unsafe": "blocked_input"}.get(question_type, "grounded"),
        "annotation_status": PENDING, "annotator": None, "reviewer": None, "notes": None,
    }


@pytest.fixture
def plan(tmp_path):
    path = tmp_path / "question_plan.jsonl"
    write_jsonl(path, [slot(1, "answerable_direct"), slot(2, "answerable_cross_passage"),
                       slot(3, "insufficient_evidence"), slot(4, "answerable_direct", "holdout")])
    return path


@pytest.fixture
def corpus():
    return Corpus(page_counts={RELIATEL: 196, "LBNL-RTU-DATASET-GUIDE-2022": 26},
                  sections={(RELIATEL, 64): {"Economizer Fault Detection and Diagnostics"},
                            (RELIATEL, 65): {"BACnet® Communications Interface (BCI)"}})


@pytest.fixture(autouse=True)
def no_selection_file(monkeypatch, tmp_path):
    monkeypatch.setattr(question_sheet, "SELECTION_INPUTS", tmp_path / "none.json")


def exported(plan, tmp_path, split="development"):
    path = tmp_path / f"題目_{split}.csv"
    export_sheet(plan, split, path)
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return path, list(csv.DictReader(handle))


def save(path, rows, encoding="utf-8-sig"):
    with path.open("w", encoding=encoding, newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=question_sheet.COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def fill_direct(row, confirmed="V"):
    row.update({"問題": "外氣風門故障偵測怎麼判斷？", "答案要點": "比較命令位置和回授位置\n命令是 2-10 Vdc 訊號",
                "引用": "RELIATEL 64 Economizer Fault Detection and Diagnostics", "核對者": "品臻",
                "已確認": confirmed})


def test_export_splits_development_and_holdout(plan, tmp_path):
    """development 和 holdout 分成兩個檔案：開發時只看 development。"""
    _, development = exported(plan, tmp_path, "development")
    _, holdout = exported(plan, tmp_path, "holdout")
    assert [row["題號"] for row in development] == ["M4-Q-001", "M4-Q-002", "M4-Q-003"]
    assert [row["題號"] for row in holdout] == ["M4-Q-004"]
    assert development[0]["題型"] == "answerable_direct（直接查得到）"


def test_export_never_overwrites_existing_sheet(plan, tmp_path):
    path, _ = exported(plan, tmp_path)
    with pytest.raises(FileExistsError):
        export_sheet(plan, "development", path)


def test_confirmed_row_becomes_approved_with_structured_citation(plan, tmp_path, corpus):
    path, rows = exported(plan, tmp_path)
    fill_direct(rows[0])
    save(path, rows)
    problems, _, stats = import_sheets([path], plan, corpus)
    assert problems == []
    row = read_jsonl(plan)[0]
    assert row["annotation_status"] == APPROVED
    assert row["expected_pages_or_sections"] == [
        {"document_id": RELIATEL, "page": 64, "section": "Economizer Fault Detection and Diagnostics"}]
    assert row["expected_document_ids"] == [RELIATEL]
    assert row["required_answer_points"] == ["比較命令位置和回授位置", "命令是 2-10 Vdc 訊號"]
    assert stats["development"] == {"filled": 1, "approved": 1, "total": 3}


def test_unconfirmed_row_is_saved_but_stays_pending(plan, tmp_path, corpus):
    path, rows = exported(plan, tmp_path)
    fill_direct(rows[0], confirmed="")
    rows[0]["備註"] = "AI 協助草擬，待人工核對"
    save(path, rows)
    assert import_sheets([path], plan, corpus)[0] == []
    row = read_jsonl(plan)[0]
    assert row["annotation_status"] == PENDING
    assert row["question"] == "外氣風門故障偵測怎麼判斷？"
    assert row["notes"] == "AI 協助草擬，待人工核對"


def test_round_trip_keeps_content(plan, tmp_path, corpus):
    path, rows = exported(plan, tmp_path)
    fill_direct(rows[0])
    save(path, rows)
    import_sheets([path], plan, corpus)
    path.unlink()
    _, again = exported(plan, tmp_path)
    assert again[0]["引用"] == "RELIATEL 64 Economizer Fault Detection and Diagnostics"
    assert again[0]["已確認"] == "V"


@pytest.mark.parametrize("column, value", [("split", "holdout"), ("題型", "insufficient_evidence")])
def test_split_and_type_cannot_be_changed(plan, tmp_path, corpus, column, value):
    """split 一改，等於把看過的題目搬進鎖定測試。"""
    path, rows = exported(plan, tmp_path)
    rows[0][column] = value
    save(path, rows)
    problems, _, _ = import_sheets([path], plan, corpus)
    assert any("不能改" in problem for problem in problems)
    assert read_jsonl(plan)[0]["split"] == "development"


def test_errors_leave_question_plan_untouched(plan, tmp_path, corpus):
    before = plan.read_text(encoding="utf-8")
    path, rows = exported(plan, tmp_path)
    fill_direct(rows[0])
    rows[0]["引用"] = "RELIATEL 999"
    save(path, rows)
    problems, _, _ = import_sheets([path], plan, corpus)
    assert any("沒有第 999 頁" in problem for problem in problems)
    assert plan.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("citation, message", [
    ("CARRIER 5", "不認得文件"),
    ("第六十四頁", "看不懂"),
])
def test_bad_citations_are_rejected(plan, tmp_path, corpus, citation, message):
    path, rows = exported(plan, tmp_path)
    fill_direct(rows[0])
    rows[0]["引用"] = citation
    save(path, rows)
    problems, _, _ = import_sheets([path], plan, corpus)
    assert any(message in problem for problem in problems)


def test_page_without_chunks_or_other_section_only_warns(plan, tmp_path, corpus):
    path, rows = exported(plan, tmp_path)
    fill_direct(rows[0])
    rows[0]["引用"] = "RELIATEL 5\nRELIATEL 65 Some Other Heading"
    save(path, rows)
    problems, notices, _ = import_sheets([path], plan, corpus)
    assert problems == []
    assert any("沒有切出段落" in notice for notice in notices)
    assert any("章節是" in notice for notice in notices)


def test_confirmed_rows_need_required_fields(plan, tmp_path, corpus):
    path, rows = exported(plan, tmp_path)
    rows[1].update({"問題": "BCI 會回報哪些風門診斷？", "答案要點": "不在調節", "引用": "RELIATEL 65",
                    "核對者": "品臻", "已確認": "V"})                    # 跨段落題只有一頁
    rows[2].update({"問題": "壓縮機保固還剩幾年？", "核對者": "品臻", "已確認": "V"})  # 沒寫拒答原因
    save(path, rows)
    problems, _, _ = import_sheets([path], plan, corpus)
    assert any("M4-Q-002" in problem and "至少兩個不同的引用" in problem for problem in problems)
    assert any("M4-Q-003" in problem and "拒答原因" in problem for problem in problems)


def test_cross_passage_can_use_two_sections_on_one_page(plan, tmp_path, corpus):
    """Precedent 整份只有 2 個 PDF 頁：同一頁的兩個小節也算跨段落。"""
    path, rows = exported(plan, tmp_path)
    rows[1].update({"問題": "BCI 會回報哪些風門診斷？", "答案要點": "不在調節",
                    "引用": "RELIATEL 65 Mixed Air Temperature Low Limit Diagnostic\n"
                            "RELIATEL 65 BACnet® Communications Interface (BCI)",
                    "核對者": "品臻", "已確認": "V"})
    save(path, rows)
    assert import_sheets([path], plan, corpus)[0] == []


def test_dry_run_checks_without_writing(plan, tmp_path, corpus):
    before = plan.read_text(encoding="utf-8")
    path, rows = exported(plan, tmp_path)
    fill_direct(rows[0])
    save(path, rows)
    problems, _, stats = import_sheets([path], plan, corpus, dry_run=True)
    assert problems == []
    assert stats["development"]["approved"] == 1
    assert plan.read_text(encoding="utf-8") == before


def test_duplicate_and_selection_questions_are_rejected(plan, tmp_path, corpus, monkeypatch):
    path, rows = exported(plan, tmp_path)
    fill_direct(rows[0])
    rows[1].update({"問題": rows[0]["問題"]})
    rows[2].update({"問題": "選型用過的題目"})
    save(path, rows)
    monkeypatch.setattr(question_sheet, "selection_queries", lambda: {"選型用過的題目"})
    problems, _, _ = import_sheets([path], plan, corpus)
    assert any("一模一樣" in problem for problem in problems)
    assert any("選型用過" in problem for problem in problems)


def test_big5_sheet_from_excel_is_readable(plan, tmp_path, corpus):
    """繁中 Windows 的 Excel 直接「儲存」CSV 時會存成 Big5。"""
    path, rows = exported(plan, tmp_path)
    fill_direct(rows[0])
    save(path, rows, encoding="cp950")
    problems, notices, _ = import_sheets([path], plan, corpus)
    assert problems == []
    assert any("Big5" in notice for notice in notices)
    assert read_jsonl(plan)[0]["question"] == "外氣風門故障偵測怎麼判斷？"
