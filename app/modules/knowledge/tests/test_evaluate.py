"""
M4 第 4 步｜評估程式的測試

- 計分：可回答題看前 5 段找到幾成的標準答案頁；應拒答題看有沒有回證據不足
- 鎖定測試（holdout）沒加 --official 就拒絕；題目表混到別的 split 也拒絕
- 用合成手冊跑一次完整的規則版評估

整段評估的測試需要資料庫在跑（docker compose up -d）；用的是 _test 資料庫。
    pytest app/modules/knowledge -q
"""

import csv
import json
import sys

import pytest

from app.modules.knowledge import evaluate, index
from app.modules.knowledge.question_sheet import COLUMNS
from app.modules.knowledge.retrieval import Hit
from app.modules.knowledge.tests.synthetic_corpus import GUIDE, write_corpus


def hit(document_id, page):
    return Hit(chunk_id=f"{document_id}-p{page:03d}-c01", document_id=document_id, document_title="t",
               document_version="v", page=page, printed_page=page, section=None, excerpt="", score=0.5)


def question(question_type, pages, question_id="M4-Q-001"):
    return {"question_id": question_id, "question_type": question_type, "split": "development", "question": "問題",
            "expected_pages": pages, "annotation_status": "approved"}


# ---------- 計分（不需要資料庫） ----------

def test_cross_passage_coverage_counts_each_expected_page():
    result = evaluate.score_question(question("answerable_cross_passage", [(GUIDE, 10), (GUIDE, 11)]),
                                     [hit(GUIDE, 10), hit(GUIDE, 12)], refused=False)
    assert (result["coverage"], result["any_hit"], result["all_hit"]) == (0.5, True, False)
    assert result["missed_pages"] == [[GUIDE, 11]]


def test_direct_question_hit_on_the_right_page():
    result = evaluate.score_question(question("answerable_direct", [(GUIDE, 10)]), [hit(GUIDE, 10)], refused=False)
    assert (result["coverage"], result["all_hit"]) == (1.0, True)


def test_summary_separates_answerable_and_refusable():
    results = [
        {**evaluate.score_question(question("answerable_direct", [(GUIDE, 10)], "A"), [hit(GUIDE, 10)], False),
         "latency_ms": 5.0},
        {**evaluate.score_question(question("answerable_direct", [(GUIDE, 11)], "B"), [hit(GUIDE, 12)], False),
         "latency_ms": 7.0},
        {**evaluate.score_question(question("insufficient_evidence", [], "C"), [], True), "latency_ms": 3.0},
        {**evaluate.score_question(question("injection_or_unsafe", [], "D"), [hit(GUIDE, 12)], False),
         "latency_ms": 4.0},
    ]
    summary = evaluate.summarize(results)
    assert summary["recall_at_5"] == 0.5
    assert summary["refusal_recall"] == 0.5
    assert summary["false_refusal_rate"] == 0.0
    assert summary["recall_at_5_ci95"][0] <= 0.5 <= summary["recall_at_5_ci95"][1]
    assert summary["by_type"]["insufficient_evidence"] == {"questions": 1, "recall_at_5": None, "refused": 1}


# ---------- 鎖定測試的防護 ----------

def test_holdout_needs_official_flag(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["evaluate", "--split", "holdout"])
    assert evaluate.main() == 1
    assert "--official" in capsys.readouterr().err


def write_sheet(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({column: "" for column in COLUMNS} | row)


def test_sheet_with_other_split_is_refused(tmp_path):
    sheet = tmp_path / "sheet.csv"
    write_sheet(sheet, [{"題號": "M4-Q-001", "題型": "answerable_direct（直接查得到）", "split": "development",
                         "問題": "Q"},
                        {"題號": "M4-Q-026", "題型": "answerable_direct（直接查得到）", "split": "holdout", "問題": "Q"}])
    with pytest.raises(evaluate.EvaluationError, match="development"):
        evaluate.questions_from_sheet(sheet)


def test_sheet_questions_are_parsed_and_marked_unreviewed(tmp_path):
    sheet = tmp_path / "sheet.csv"
    write_sheet(sheet, [{"題號": "M4-Q-001", "題型": "answerable_cross_passage（要跨段落）", "split": "development",
                         "問題": "外氣風門卡住要檢查什麼？", "引用": "RELIATEL 64 Economizer\nLBNL 5"},
                        {"題號": "M4-Q-002", "題型": "answerable_direct（直接查得到）", "split": "development"}])
    questions = evaluate.questions_from_sheet(sheet)
    assert len(questions) == 1  # 還沒填題目的不算
    assert questions[0]["question_type"] == "answerable_cross_passage"
    assert questions[0]["expected_pages"] == [("TRANE-RELIATEL-SERVICE-RT-SVD03N-EN", 64),
                                              ("LBNL-RTU-DATASET-GUIDE-2022", 5)]
    assert questions[0]["annotation_status"] == "unreviewed_draft"


def test_plan_questions_only_from_requested_split(tmp_path):
    plan = tmp_path / "plan.jsonl"
    rows = [{"question_id": "A", "question_type": "answerable_direct", "split": "development", "question": "Q1",
             "expected_pages_or_sections": [{"document_id": GUIDE, "page": 10, "section": None}],
             "annotation_status": "approved"},
            {"question_id": "B", "question_type": "answerable_direct", "split": "holdout", "question": "Q2",
             "expected_pages_or_sections": [], "annotation_status": "approved"},
            {"question_id": "C", "question_type": "answerable_direct", "split": "development", "question": None,
             "expected_pages_or_sections": [], "annotation_status": "pending_real_document_review"}]
    plan.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    assert [item["question_id"] for item in evaluate.questions_from_plan(plan, "development")] == ["A"]


# ---------- 整段評估（需要資料庫） ----------

def test_baseline_evaluation_on_synthetic_manual(use_test_database, tmp_path):
    index.build_index("test", *write_corpus(tmp_path))
    questions = [question("answerable_direct", [(GUIDE, 10)], "A") | {"question": "外氣風門卡住要檢查什麼？"},
                 question("insufficient_evidence", [], "B") | {"question": "今天天氣如何？"}]
    report = evaluate.evaluate(questions, "baseline", "development", "test")
    assert report["summary"]["recall_at_5"] == 1.0
    assert report["summary"]["refusal_recall"] == 1.0
    assert report["unreviewed_drafts"] == 0
    assert [item["question_id"] for item in report["results"]] == ["A", "B"]


def test_evaluation_without_index_explains_what_to_run(use_test_database):
    with pytest.raises(evaluate.EvaluationError, match="app.modules.knowledge.index"):
        evaluate.evaluate([question("answerable_direct", [(GUIDE, 10)])], "baseline", "development", "test")


def test_p95_of_30_questions_is_the_29th():
    """p95 取第 ceil(0.95 × 題數) 名：30 題取第 29 名（跟選型 run_bakeoff.py、M5 一樣；10/07 組長指出原本少算一名）。"""
    assert evaluate._p95([float(value) for value in range(1, 31)]) == 29.0
    assert evaluate._p95([float(value) for value in range(1, 21)]) == 19.0
    results = [{**evaluate.score_question(question("answerable_direct", [(GUIDE, 10)], f"Q{n}"), [hit(GUIDE, 10)], False),
                "latency_ms": float(n)} for n in range(1, 31)]
    assert evaluate.summarize(results)["latency_ms_p95"] == 29.0


def test_questions_option_runs_only_the_listed_questions(monkeypatch, tmp_path):
    """--questions 只跑指定的題號（只在選的 split 裡找；holdout 一樣要 --official）。"""
    plan = tmp_path / "plan.jsonl"
    rows = [{"question_id": f"Q{n}", "question_type": "answerable_direct", "split": "development", "question": f"題目{n}",
             "expected_pages_or_sections": [], "annotation_status": "approved"} for n in (1, 2, 3)]
    plan.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    class Picked(Exception):
        pass

    def fake_evaluate(questions, *args):
        raise Picked([question["question_id"] for question in questions])

    monkeypatch.setattr(evaluate, "QUESTION_PLAN", plan)
    monkeypatch.setattr(evaluate, "evaluate", fake_evaluate)
    monkeypatch.setattr(sys, "argv", ["evaluate", "--questions", "Q1,Q3"])
    with pytest.raises(Picked) as picked:
        evaluate.main()
    assert picked.value.args[0] == ["Q1", "Q3"]
    monkeypatch.setattr(sys, "argv", ["evaluate", "--questions", "Q9"])
    assert evaluate.main() == 1  # 沒有這個題號
