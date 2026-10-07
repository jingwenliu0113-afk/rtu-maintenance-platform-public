"""
M1 審查表（review_sheet.py）：轉出、在 Excel 改、轉回。重點是「沒填已確認就不會變成 approved」。

用 tmp_path 裡的假資料，不碰真的 cases.jsonl。
    pytest app/modules/intake/tests/test_review_sheet.py -q
"""

import csv
from pathlib import Path

import pytest

from data_factory.common import read_jsonl, write_jsonl

from app.modules.intake.review_sheet import (COLUMNS, check_evidence, export_sheet, format_evidence_report,
                                             import_sheets, read_sheet)

# make_case 那筆有值的欄位，每個一段報修人的原話（勾「已確認」時一定要有，組長審查 #29）
FULL_EVIDENCE = "地點：一廠\n設備編號：RTU-01\n症狀：送風不冷\n影響程度：還可以忍受"


def make_case(case_id: str = "M1-001", split: str = "development") -> dict:
    """長得跟 data_factory 產生的一筆一樣（generate_m1.py 的 _scenario），對話已由本機 AI 產生。"""
    return {
        "evaluation_case_id": case_id,
        "split": split,
        "scenario_group_id": f"G-{case_id}",
        "tags": ["missing_required_field"],
        "fault_hint_for_coverage_only": "oa_damper_stuck",
        "ground_truth": {
            "fields": {"site_code": "TY-PLANT-01", "site_name": "桃園一廠", "asset_id": "RTU-01",
                       "asset_description": None, "symptom_summary": "送風不冷，室內變得很悶", "observed_at": None,
                       "observed_at_unknown": True, "impact_level": "low", "safety_concern": None,
                       "reporter_id": "demo-reporter-01"},
            "missing_fields": ["observed_at", "safety_concern"],
            "next_question": "現場是否有煙霧、火花、焦味或其他安全疑慮？",
        },
        "generation": {"prompt": "…", "model_id": "qwen3.5:9b-q4_K_M", "status": "pending_manual_review",
                       "conversation": [{"role": "reporter", "text": "一廠 RTU-01 送風不冷，今天早上開始的，還可以忍受"},
                                        {"role": "assistant", "text": "現場有焦味嗎？"}]},
        "manual_review": {"status": "pending", "reviewer": None, "reviewed_at": None,
                          "provenance": "ai_draft_requires_full_review", "notes": None},
        "seed": 1,
    }


@pytest.fixture
def cases(tmp_path: Path) -> Path:
    path = tmp_path / "cases.jsonl"
    write_jsonl(path, [make_case("M1-001"), make_case("M1-002"), make_case("M1-003", "holdout")])
    return path


def export(cases: Path, tmp_path: Path, split: str = "development") -> tuple[Path, list[dict]]:
    sheet = tmp_path / f"{split}.csv"
    export_sheet(cases, split, sheet)
    rows, _ = read_sheet(sheet)
    return sheet, rows


def save(sheet: Path, rows: list[dict], encoding: str = "utf-8-sig") -> None:
    with sheet.open("w", encoding=encoding, newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def test_export_is_readable_and_split_separated(cases, tmp_path):
    sheet, rows = export(cases, tmp_path)
    assert sheet.read_bytes().startswith(b"\xef\xbb\xbf"), "要有 BOM，Excel 雙擊才不會亂碼"
    assert [row["題號"] for row in rows] == ["M1-001", "M1-002"], "holdout 不能出現在 development 的表裡"
    row = rows[0]
    assert row["對話"] == "報修人：一廠 RTU-01 送風不冷，今天早上開始的，還可以忍受\n客服：現場有焦味嗎？"
    assert (row["地點"], row["設備編號"], row["開始時間"], row["安全疑慮"]) == ("TY-PLANT-01", "RTU-01", "未知", "不確定")
    assert row["缺漏欄位"] == "開始時間、安全疑慮"
    assert row["第一個追問"] == "安全疑慮"
    assert row["已確認"] == "", "AI 草稿轉出來一定是未確認"


def test_sent_at_defaults_and_can_be_changed(cases, tmp_path):
    """報修時間是換算「今天」「昨天」的基準；資料產生器沒給，先用預設值，可以在表裡改。"""
    sheet, rows = export(cases, tmp_path)
    assert rows[0]["報修時間"] == "2026-09-21T18:00:00+08:00"
    rows[0]["報修時間"] = "2026-09-05T10:30:00+08:00"
    rows[1]["報修時間"] = "昨天"
    save(sheet, rows)
    _, _, problems = import_sheets([sheet], cases)
    assert any("報修時間" in p for p in problems)
    rows[1]["報修時間"] = ""
    save(sheet, rows)
    import_sheets([sheet], cases)
    saved = read_jsonl(cases)
    assert saved[0]["sent_at"] == "2026-09-05T10:30:00+08:00"
    assert saved[1]["sent_at"] == "2026-09-21T18:00:00+08:00"


def test_export_does_not_overwrite(cases, tmp_path):
    export(cases, tmp_path)
    with pytest.raises(FileExistsError):
        export_sheet(cases, "development", tmp_path / "development.csv")


def test_unconfirmed_rows_stay_pending(cases, tmp_path):
    """沒填「已確認」：改的內容會存回去，但 status 一律是 pending（tasks/M1 第 3 步：絕對不要自動標成已確認）。"""
    sheet, rows = export(cases, tmp_path)
    rows[0]["影響程度"] = "medium"
    save(sheet, rows)
    updated, approved, problems = import_sheets([sheet], cases)
    assert (updated, approved, problems) == (2, 0, [])
    row = read_jsonl(cases)[0]
    assert row["ground_truth"]["fields"]["impact_level"] == "medium"
    assert row["manual_review"]["status"] == "pending"


def test_confirmed_row_becomes_approved_with_reviewer(cases, tmp_path):
    sheet, rows = export(cases, tmp_path)
    rows[0].update({"已確認": "V", "核對者": "王小明", "開始時間": "2026-09-01T08:00:00+08:00",
                    "缺漏欄位": "安全疑慮", "證據片段": FULL_EVIDENCE + "\n開始時間：今天早上"})
    save(sheet, rows)
    _, approved, problems = import_sheets([sheet], cases)
    assert (approved, problems) == (1, [])
    row = read_jsonl(cases)[0]
    review, truth = row["manual_review"], row["ground_truth"]
    assert (review["status"], review["reviewer"]) == ("approved", "王小明") and review["reviewed_at"]
    assert truth["fields"]["observed_at"] == "2026-09-01T08:00:00+08:00"
    assert truth["fields"]["observed_at_unknown"] is False
    assert truth["missing_fields"] == ["safety_concern"]
    assert truth["next_question_field"] == "safety_concern"
    assert truth["evidence"] == {"site_code": ["一廠"], "asset_id": ["RTU-01"], "symptom_summary": ["送風不冷"],
                                 "impact_level": ["還可以忍受"], "observed_at": ["今天早上"]}
    assert read_jsonl(cases)[1]["manual_review"]["status"] == "pending", "沒勾的那筆不受影響"


def test_confirmed_row_needs_evidence_for_every_field_with_a_value(cases, tmp_path):
    """docs/01 第 5.3 節：標準答案要能追溯到原文。有確定值的欄位都要有證據（組長審查 #29）。"""
    sheet, rows = export(cases, tmp_path)
    rows[0].update({"已確認": "V", "核對者": "王小明", "證據片段": "設備編號：RTU-01"})
    save(sheet, rows)
    _, approved, problems = import_sheets([sheet], cases)
    assert approved == 0
    for label in ("地點", "症狀", "影響程度"):
        assert f"M1-001：「{label}」有值，要附證據片段" in problems
    assert not any("「設備編號」" in problem for problem in problems)
    assert not any("「開始時間」" in p or "「安全疑慮」" in p for p in problems), "沒有值（未知、不確定）的不用附"


def test_evidence_must_be_the_reporters_own_words(cases, tmp_path):
    sheet, rows = export(cases, tmp_path)
    rows[0].update({"已確認": "V", "核對者": "王小明",
                    "證據片段": FULL_EVIDENCE + "\n安全疑慮：現場有焦味嗎\n地點：二廠"})
    save(sheet, rows)
    _, approved, problems = import_sheets([sheet], cases)
    assert approved == 0
    assert "M1-001：「安全疑慮」的證據要逐字照抄報修人講的話" in problems, "客服講的話不算"
    assert "M1-001：「地點」的證據要逐字照抄報修人講的話" in problems, "對話裡沒有的不算"


def test_check_evidence_lists_only_case_ids_and_field_names(cases):
    """AI 檢查 validation／selection_pool／holdout 只能看筆數和題號，所以報告裡不能有原文或答案。"""
    rows = read_jsonl(cases)
    for row in rows:
        row["manual_review"]["status"] = "approved"
    rows[0]["ground_truth"]["evidence"] = {"site_code": ["一廠"], "asset_id": ["RTU-01"],
                                           "symptom_summary": ["送風不冷"], "impact_level": ["還可以忍受"]}
    write_jsonl(cases, rows)
    report = format_evidence_report(check_evidence(cases))
    assert "development：2 筆已確認，1 筆通過，1 筆要補" in report
    assert "holdout：1 筆已確認，0 筆通過，1 筆要補" in report
    assert "M1-002：" in report and "「地點」有值，要附證據片段" in report
    for secret in ("送風不冷", "RTU-01", "一廠", "還可以忍受", "TY-PLANT-01", "low"):
        assert secret not in report


def test_check_evidence_counts_only_hides_which_fields_have_values(cases):
    """詳細版會透露「這題哪些欄位有值」；AI 自己跑 holdout 時只能看筆數。"""
    rows = read_jsonl(cases)
    for row in rows:
        row["manual_review"]["status"] = "approved"
    write_jsonl(cases, rows)
    report = format_evidence_report(check_evidence(cases), counts_only=True)
    assert report.splitlines() == ["development：2 筆已確認，0 筆通過，2 筆要補", "validation：0 筆已確認，0 筆通過，0 筆要補",
                                   "selection_pool：0 筆已確認，0 筆通過，0 筆要補", "holdout：1 筆已確認，0 筆通過，1 筆要補"]


def test_unchecking_confirmed_goes_back_to_pending(cases, tmp_path):
    sheet, rows = export(cases, tmp_path)
    rows[0].update({"已確認": "V", "核對者": "王小明", "證據片段": FULL_EVIDENCE})
    save(sheet, rows)
    import_sheets([sheet], cases)
    assert read_jsonl(cases)[0]["manual_review"]["status"] == "approved"
    rows[0]["已確認"] = ""
    save(sheet, rows)
    import_sheets([sheet], cases)
    assert read_jsonl(cases)[0]["manual_review"]["status"] == "pending"


def test_edited_conversation_is_saved_and_marked(cases, tmp_path):
    sheet, rows = export(cases, tmp_path)
    rows[0]["對話"] = "報修人：一廠 RTU-01 送風不冷，已經很悶\n客服：現場有焦味嗎？\n報修人：沒有"
    save(sheet, rows)
    import_sheets([sheet], cases)
    generation = read_jsonl(cases)[0]["generation"]
    assert generation["conversation"][-1] == {"role": "reporter", "text": "沒有"}
    assert generation["edited_by_reviewer"] is True


def test_excel_big5_csv_is_readable(cases, tmp_path):
    """Excel 直接按「儲存」可能存成 Big5（cp950），也要讀得懂。"""
    sheet, rows = export(cases, tmp_path)
    save(sheet, rows, encoding="cp950")
    _, _, problems = import_sheets([sheet], cases)
    assert problems == []


@pytest.mark.parametrize("change,problem", [
    ({"split": "holdout"}, "「split」不能改"),
    ({"題號": "M1-999"}, "找不到題號"),
    ({"設備編號": "RTU-15"}, "不在名冊"),
    ({"地點": "桃園二廠"}, "不在名冊"),
    ({"影響程度": "critical"}, "影響程度"),
    ({"安全疑慮": "也許"}, "安全疑慮"),
    ({"開始時間": "昨天"}, "看不懂"),
    ({"缺漏欄位": "電話"}, "不是欄位名稱"),
    ({"已確認": "V"}, "要填核對者"),
    ({"對話": "一廠 RTU-01 不冷"}, "報修人："),
    ({"設備編號": "", "設備描述": "", "缺漏欄位": ""}, "缺漏欄位要列設備編號"),
])
def test_bad_rows_block_the_whole_import(cases, tmp_path, change, problem):
    """有任何一列看不懂就整批不寫入，不會只寫一半。"""
    before = cases.read_bytes()
    sheet, rows = export(cases, tmp_path)
    rows[0].update(change)
    save(sheet, rows)
    updated, _, problems = import_sheets([sheet], cases)
    assert updated == 0
    assert any(problem in p for p in problems), problems
    assert cases.read_bytes() == before


def test_tab_separated_save_says_how_to_fix(cases, tmp_path):
    """Excel 存成「文字檔（Tab 字元分隔）」但副檔名還是 .csv：要講清楚是存檔格式的問題。"""
    sheet, rows = export(cases, tmp_path)
    with sheet.open("w", encoding="cp950", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)
    updated, _, problems = import_sheets([sheet], cases)
    assert updated == 0
    assert any("Tab" in p and "CSV UTF-8" in p for p in problems), problems


def test_question_marks_from_big5_save_are_blocked(cases, tmp_path):
    """Big5 存不了的字（例如簡體「对」）會被 Excel 換成「?」，不能當成審查者改的對話寫進去。"""
    sheet, rows = export(cases, tmp_path)
    rows[0]["對話"] = rows[0]["對話"].replace("報修人：", "報修人：?", 1)
    save(sheet, rows)
    updated, _, problems = import_sheets([sheet], cases)
    assert updated == 0
    assert any("?" in p and "CSV UTF-8" in p for p in problems), problems


def test_asset_never_mentioned_is_allowed_when_listed_as_missing(cases, tmp_path):
    """對話裡報修人從沒講是哪一台：設備編號、描述照實留空，缺漏欄位列設備編號就可以轉回。"""
    sheet, rows = export(cases, tmp_path)
    rows[0].update({"設備編號": "", "設備描述": "", "缺漏欄位": "設備編號、開始時間"})
    save(sheet, rows)
    _, _, problems = import_sheets([sheet], cases)
    assert problems == []
    case = read_jsonl(cases)[0]
    assert (case["ground_truth"]["fields"]["asset_id"], case["ground_truth"]["fields"]["asset_description"]) == (None, None)
    assert "asset_id" in case["ground_truth"]["missing_fields"]


def test_site_can_be_written_in_chinese(cases, tmp_path):
    sheet, rows = export(cases, tmp_path)
    rows[0]["地點"] = "台中倉庫"
    save(sheet, rows)
    import_sheets([sheet], cases)
    fields = read_jsonl(cases)[0]["ground_truth"]["fields"]
    assert (fields["site_code"], fields["site_name"]) == ("TC-WH-01", "台中倉庫")
