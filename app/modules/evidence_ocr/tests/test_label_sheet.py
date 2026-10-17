"""
M2 影像標註核對表（label_sheet.py）：用自己做的小資料，不碰真的 labels.jsonl。

    pytest app/modules/evidence_ocr/tests/test_label_sheet.py -q
"""

import csv
import zipfile
from pathlib import Path

import pytest

from data_factory.common import read_jsonl

from app.modules.evidence_ocr import label_sheet, labeling, xlsx
from app.modules.evidence_ocr.tests.m2_fixtures import PHOTO_CORNERS, PHOTO_SIZE, make_release


@pytest.fixture
def labels(tmp_path: Path) -> Path:
    return make_release(tmp_path / "m2")


def export(labels: Path, split: str = "development") -> Path:
    output = labels.parent.parent / f"sheet_{split}.xlsx"
    label_sheet.export_sheet(labels, split, output)
    return output


def read(path: Path) -> list[dict]:
    return label_sheet.read_sheet(path)[0]


def write(path: Path, rows: list[dict], encoding: str = "utf-8-sig",
          columns: tuple[str, ...] = label_sheet.COLUMNS + (label_sheet.LABEL_VERSION_COLUMN,)) -> None:
    """改完存回去：.xlsx 照 Excel 的格式寫，.csv 用指定的編碼和欄位（模擬舊版核對表）。"""
    if path.suffix == ".xlsx":
        xlsx.write_workbook(path, tuple(rows[0]) if rows else label_sheet.COLUMNS, rows)
        return
    with path.open("w", encoding=encoding, newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")   # 舊版沒有「核對表版本」欄
        writer.writeheader()
        writer.writerows(rows)


def edit(path: Path, image_id: str, **changes: str) -> None:
    rows = read(path)
    for row in rows:
        if row["圖片編號"] == image_id:
            row.update(changes)
    write(path, rows)


def row_of(labels: Path, image_id: str) -> dict:
    return next(r for r in read_jsonl(labels) if r["image_id"] == image_id)


def label_phone(labels: Path) -> None:
    rows = labeling.load_rows(labels)
    rows = [labeling.apply_photo_label(r, "images/phone/m2_phone_001.jpg", PHOTO_CORNERS, *PHOTO_SIZE, "readable")[0]
            if r["image_id"] == "M2-PHONE-001" else r for r in rows]
    labeling.save_rows(labels, rows)


def test_export_one_row_per_image_with_link(labels):
    path = export(labels)
    assert zipfile.is_zipfile(path), "是真的 .xlsx"
    rows = {row["圖片編號"]: row for row in read(path)}
    assert set(rows) == {"M2-CLEAN-001", "M2-PHONE-001", "M2-NEG-004", "M2-NEG-005", "M2-NEG-010"}
    clean = rows["M2-CLEAN-001"]
    assert clean["圖檔路徑"] == "images/clean/m2_clean_001.png"
    assert clean["開圖"] == "開圖"
    with zipfile.ZipFile(path) as archive:
        rels = archive.read("xl/worksheets/_rels/sheet1.xml.rels").decode("utf-8")
    assert 'Target="m2/images/clean/m2_clean_001.png"' in rels, "相對於核對表的路徑，換電腦也能開"
    assert "m2_phone_001" not in rels, "還沒標的手機照片沒有連結"
    assert clean["警報碼"] == "E07" and clean["讀值"] == "SAT 12.0 C；RAT 22.0 C；OAD 35 %"
    assert clean["標註進度"] == "可以核對" and clean["已確認"] == ""
    assert rows["M2-PHONE-001"]["標註進度"] == "螢幕範圍還沒標"
    assert rows["M2-NEG-010"]["標註進度"].startswith("重複圖")
    assert rows["M2-NEG-010"]["種類"] == "負例：非設備畫面"


def test_export_does_not_overwrite(labels):
    path = export(labels)
    with pytest.raises(FileExistsError):
        label_sheet.export_sheet(labels, "development", path)


def test_only_confirmed_rows_become_approved(labels):
    path = export(labels)
    edit(path, "M2-CLEAN-001", 核對者="測試者", 已確認="V")
    edit(path, "M2-NEG-004", 核對者="測試者", 備註="看過了但還沒確定")
    updated, approved, problems, _ = label_sheet.import_sheets([path], labels)
    assert problems == [] and updated == 2 and approved == 1, "只寫回有改的兩列"
    clean = row_of(labels, "M2-CLEAN-001")
    assert clean["manual_review"]["status"] == "approved" and clean["manual_review"]["reviewer"] == "測試者"
    assert clean["manual_review"]["reviewed_at"]
    negative = row_of(labels, "M2-NEG-004")
    assert negative["manual_review"]["status"] == "pending", "沒填已確認就不會 approved"
    assert negative["manual_review"]["notes"] == "看過了但還沒確定"


def test_unconfirming_goes_back_to_pending(labels):
    path = export(labels)
    edit(path, "M2-CLEAN-001", 核對者="測試者", 已確認="V")
    label_sheet.import_sheets([path], labels)
    edit(path, "M2-CLEAN-001", 已確認="")
    label_sheet.import_sheets([path], labels)
    assert row_of(labels, "M2-CLEAN-001")["manual_review"]["status"] == "pending"


def test_corrections_are_written_and_bbox_kept(labels):
    path = export(labels)
    edit(path, "M2-CLEAN-001", 讀值="SAT 12.0 C；RAT 22.0 C",
         品質問題="glare")
    _, _, problems, _ = label_sheet.import_sheets([path], labels)
    assert problems == []
    row = row_of(labels, "M2-CLEAN-001")
    assert [r["name"] for r in row["ground_truth"]["readings"]] == ["SAT", "RAT"]
    assert row["ground_truth"]["readings"][1]["bbox"] == [55, 230, 232, 251], "bbox 跟著名稱沿用"
    assert row["quality_issues"] == ["glare"]


@pytest.mark.parametrize("changes, message", [
    ({"split": "holdout"}, "「split」不能改"),
    ({"警報碼": "7"}, "E 加兩位數字"),
    ({"警報碼": "E12"}, "不一致"),
    ({"讀值": "SAT 13.0 C"}, "沒有出現在完整文字"),
    ({"讀值": "XYZ 1 C"}, "原本沒有"),
    ({"讀值": "SAT twelve C"}, "名稱 數值 單位"),
    ({"品質狀態": "ok"}, "品質狀態"),
    ({"品質問題": "dirty"}, "品質問題"),
    ({"品質狀態": "needs_recapture"}, "要空白"),
    ({"已確認": "V"}, "要填核對者"),
])
def test_bad_cells_block_the_whole_import(labels, changes, message):
    path = export(labels)
    edit(path, "M2-NEG-004", 核對者="測試者", 已確認="V")
    edit(path, "M2-CLEAN-001", **changes)
    before = labels.read_bytes()
    _, _, problems, _ = label_sheet.import_sheets([path], labels)
    assert any(message in problem for problem in problems), problems
    assert labels.read_bytes() == before, "有任何一格不對就整批不寫入"


def test_cannot_confirm_unlabeled_or_duplicate_images(labels):
    path = export(labels)
    edit(path, "M2-PHONE-001", 核對者="測試者", 已確認="V")
    edit(path, "M2-NEG-010", 核對者="測試者", 已確認="V")
    _, _, problems, _ = label_sheet.import_sheets([path], labels)
    assert any("M2-PHONE-001" in p and "螢幕範圍還沒標" in p for p in problems)
    assert any("M2-NEG-010" in p and "重複圖" in p for p in problems)


def test_labeled_phone_photo_can_be_confirmed(labels):
    stale = export(labels)          # 先轉出、後標照片：舊表的 V 不能核准標過之後的新版本
    label_phone(labels)
    edit(stale, "M2-PHONE-001", 品質狀態="readable", 核對者="測試者", 已確認="V")
    _, _, problems, _ = label_sheet.import_sheets([stale], labels)
    assert any("M2-PHONE-001" in p and "轉出核對表後" in p for p in problems), problems
    path = labels.parent.parent / "sheet_after_labeling.xlsx"      # 標好後重新轉出再核對
    label_sheet.export_sheet(labels, "development", path)
    edit(path, "M2-PHONE-001", 品質狀態="readable", 核對者="測試者", 已確認="V")
    _, approved, problems, _ = label_sheet.import_sheets([path], labels)
    assert problems == [] and approved == 1
    row = row_of(labels, "M2-PHONE-001")
    assert row["ground_truth"]["screen_region"] == PHOTO_CORNERS, "核對表不會蓋掉網頁標的位置"
    assert row["ground_truth"]["readings"][0]["bbox"] == [110, 380, 464, 422]


def test_reads_old_big5_csv(labels):
    rows = read(export(labels))
    for row in rows:
        if row["圖片編號"] == "M2-CLEAN-001":
            row.update(核對者="測試者", 已確認="V")
    path = labels.parent.parent / "old.csv"
    write(path, rows, encoding="cp950")
    _, approved, problems, _ = label_sheet.import_sheets([path], labels)
    assert problems == [] and approved == 1


def test_sheet_without_label_version_cannot_confirm(labels):
    """沒有「標註版本」欄的核對表（這個功能之前轉出的）不知道核對的是哪一版，不能用來確認；其他欄位照樣可以改。"""
    rows = read(export(labels))
    for row in rows:
        if row["圖片編號"] == "M2-CLEAN-001":
            row.update(核對者="測試者", 已確認="V")
    path = labels.parent.parent / "old_no_version.csv"
    write(path, rows, columns=label_sheet.COLUMNS)
    _, _, problems, _ = label_sheet.import_sheets([path], labels)
    assert any("M2-CLEAN-001" in problem and "標註版本" in problem for problem in problems), problems


def test_text_change_gives_notice(labels):
    path = export(labels)
    edit(path, "M2-CLEAN-001", 完整文字="RTU CONTROL ALARM E07 SAT 12.0 C OAD 35 % RAT 22.0 C")
    _, _, problems, notices = label_sheet.import_sheets([path], labels)
    assert problems == [] and any("text_regions" in n for n in notices)


def test_default_sheet_dir_is_inside_m2_and_only_excel_lock_files_ignored(labels, monkeypatch):
    sheet_dir = labels.parent / "review"
    monkeypatch.setattr(label_sheet, "SHEET_DIR", sheet_dir)
    label_sheet.export_sheet(labels, "development", sheet_dir / "影像標註_development.xlsx")
    assert (sheet_dir / ".gitignore").read_text(encoding="utf-8").splitlines()[-1] == "~$*", "只擋 Excel 的暫存檔，核對表本身要提交"
    assert label_sheet.M2_DIR.parts[-3:] == ("releases", "draft-v001", "m2")


def test_untouched_rows_in_an_old_sheet_do_not_undo_confirmations(labels):
    old = export(labels)                                   # 先轉出一份，什麼都不改
    newer = old.with_name("newer.xlsx")
    label_sheet.export_sheet(labels, "development", newer)
    edit(newer, "M2-CLEAN-001", 核對者="測試者", 已確認="V")
    label_sheet.import_sheets([newer], labels)
    updated, approved, problems, _ = label_sheet.import_sheets([old], labels)
    assert problems == [] and updated == 0 and approved == 1, "舊的那份沒動過，不會把已確認的退回 pending"


def test_ipad_sheet_has_all_clean_images_embedded(labels, tmp_path):
    path = tmp_path / "ipad.xlsx"
    assert label_sheet.export_ipad_sheet(labels, path) == 1
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        assert archive.read("xl/media/image1.png")[1:4] == b"PNG"
        drawing = archive.read("xl/drawings/drawing1.xml").decode("utf-8")
    assert "xl/drawings/_rels/drawing1.xml.rels" in names
    assert "<xdr:col>1</xdr:col>" in drawing, "圖在「圖片」那一欄"
    rows = read(path)
    assert [row["圖片編號"] for row in rows] == ["M2-CLEAN-001"], "只放乾淨合成圖"
    edit(path, "M2-CLEAN-001", 核對者="測試者", 已確認="V")
    _, approved, problems, _ = label_sheet.import_sheets([path], labels)
    assert problems == [] and approved == 1
