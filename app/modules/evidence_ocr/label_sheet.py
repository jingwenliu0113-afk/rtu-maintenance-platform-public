"""
M2 的 120 張核心影像：轉成 Excel 能開的核對表、逐張核對完再轉回 labels.jsonl（docs/02 第 6.3 節）

    python -m app.modules.evidence_ocr.label_sheet export                  轉出核對表（已經有的不會覆蓋）
    python -m app.modules.evidence_ocr.label_sheet ipad                    60 張乾淨圖的 iPad 版（圖嵌在表格裡）
    python -m app.modules.evidence_ocr.label_sheet import 核對表.xlsx ...   核對完轉回 labels.jsonl

寫法跟 M1 的 app/modules/intake/review_sheet.py 一樣：
- 核對表放在 M2 自己的資料夾 data_factory/releases/draft-v001/m2/review/，每個 split 一個檔案，一列一張圖。
  核對表會跟著提交，換電腦也能接著核對（標準答案仍以 labels.jsonl 為準）。
  資料夾裡的 .gitignore 只擋 Excel 開檔時產生的暫存檔（~$ 開頭）。
  兩台電腦不要同時改同一份核對表：Excel 檔沒辦法合併，後推上去的會蓋掉先推的。
- 存成 Excel 檔（.xlsx，用 xlsx.py 寫，不用另外裝套件）：中文不會亂碼、直接 Ctrl+S 存檔，「開圖」連結存檔後還在。
  轉回時也讀得懂舊版的 CSV（UTF-8 或 Excel 另存的 Big5）。
- 「圖片編號、split」不能改：改了轉回時會被擋下（split 一改，等於偷看考題）。
- 轉回時，轉出後沒動過的列會略過不寫（藏起來的「核對表版本」欄），所以 iPad 版和各 split 的核對表可以各自轉回，
  不會互相把已確認的退回 pending。同一張圖在兩份裡都改了，以後轉回的那份為準。
- **只有「已確認」填 V（又填了核對者）的才會標成 approved**，其他一律維持 pending。
  有任何一格看不懂或前後矛盾，整批都不寫入。

欄位怎麼填：
- 開圖：在 Excel 點「開圖」就會用電腦的看圖程式打開這張圖（Excel 可能先問一次「是否要開啟」，選「是」）。
  手機照片還沒拍的是空白。
- 標註進度：只是提醒，改了也不會寫回。「螢幕範圍還沒標」「照片還沒標」「還沒拍」「重複圖」的不能確認。
  「可以核對（沒有完整四角…）」是 acceptance-v002 的截斷負例：標註頁勾了沒有完整四角，照樣可以確認。
  能不能確認是轉回時用 labels.jsonl 當下的狀態判斷，不是看這一欄的文字。
- 品質狀態：readable、needs_recapture、unrelated（有下拉選單）。
- 品質問題：blur、glare、overexposed、skew、cropped、too_small、blank，多個用「、」隔開；沒有就留空白。
- 完整文字：照片上看得到的字，由上而下、由左而右，用一個空白隔開。
- 警報碼：例如 E07；畫面上是 ALARM NONE 就留空白。
- 讀值：「SAT 12.4 C；RAT 23.0 C；OAD 35 %」，名稱、數值、單位之間用空白隔開，每筆用「；」隔開。
  只能改數值和單位；名稱要是原本就有的（照片裡的位置是跟著名稱走的）。
- needs_recapture、unrelated 的圖：警報碼和讀值要空白（docs/02 第 5.3 節）。
- 核對者：你的名字；已確認：你親自對照圖片逐欄核對過，才選 V。
- 藏起來的「標註版本」：轉出時這張照片＋標註的版本（labeling.review_fingerprint）。填 V 轉回時要跟現在的版本一樣；
  轉出後照片或標註又改過（例如在標註頁改了四角），舊表的 V 不能核准，要重新轉出再核對。沒有這一欄的舊表不能用來確認。
  確認時把版本記進 manual_review.fingerprint；之後照片或標註改了，這張就要重新核對（轉出時「已確認」是空白）。
"""

import argparse
import csv
import hashlib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from app.modules.evidence_ocr import overlay, xlsx
from app.modules.evidence_ocr.labeling import (LABELS, M2_DIR, NOT_FULLY_VISIBLE, QUALITY_ISSUES, QUALITY_STATUSES,
                                               copy_row, duplicates, find_photo, is_labeled, load_rows, reading_text,
                                               review_fingerprint, review_is_stale, save_rows)

SHEET_DIR = M2_DIR / "review"
# 核對表要提交（換電腦也能接著核對）；只擋 Excel 開著檔案時產生的暫存檔
SHEET_GITIGNORE = "# label_sheet.py 自動產生：Excel 開檔時的暫存檔（~$ 開頭）不提交\n~$*\n"
SPLITS = ("development", "validation", "holdout")
COLUMNS = ("圖片編號", "split", "種類", "圖檔路徑", "開圖", "標註進度", "品質狀態", "品質問題", "完整文字", "警報碼",
           "讀值", "核對者", "已確認", "備註")
LOCKED_COLUMNS = ("圖片編號", "split")
KIND_LABELS = {"clean_generated": "乾淨合成", "phone_recapture": "手機實拍", "negative": "負例"}
NEGATIVE_LABELS = {"blur": "模糊", "overexposed": "過曝", "cropped": "截斷", "blank": "空白", "unrelated": "非設備畫面"}
CONFIRMED = {"v", "✓", "是", "y", "yes", "已確認"}
SAVE_AS_HINT = "請改用 export 轉出的 .xlsx 核對；CSV 請在 Excel 另存成「CSV UTF-8（逗號分隔）」"
WIDTHS = {"圖片編號": 15, "split": 12, "種類": 18, "圖檔路徑": 34, "開圖": 7, "標註進度": 22, "品質狀態": 17,
          "品質問題": 14, "完整文字": 60, "警報碼": 8, "讀值": 34, "核對者": 10, "已確認": 8, "備註": 30}
CHOICES = {"品質狀態": QUALITY_STATUSES, "已確認": ("V",)}
# 藏起來的一欄：轉出時這一列可以改的欄位長什麼樣子。轉回時一樣代表你沒動過，就略過不寫，
# 免得一份舊的核對表把別份核對表確認過的又退回 pending（舊版 CSV 沒有這一欄，照舊全部套用）
VERSION_COLUMN = "核對表版本"
# 藏起來的另一欄：轉出時這張照片＋標註的版本。V 只能核准這個版本（轉出後改過就要重新轉出）
LABEL_VERSION_COLUMN = "標註版本"
EDITABLE_COLUMNS = ("品質狀態", "品質問題", "完整文字", "警報碼", "讀值", "核對者", "已確認", "備註")
# iPad 版：60 張乾淨合成圖放同一個檔案，圖直接嵌在表格裡（iPad 上沒有原圖資料夾也看得到），
# 圖上畫出標註的框（overlay.py），核對框的位置對不對
IPAD_SHEET = "影像標註_乾淨圖_iPad.xlsx"
IMAGE_COLUMN = f"圖片（{overlay.LEGEND}）"
IPAD_COLUMNS = ("圖片編號", IMAGE_COLUMN, "完整文字", "警報碼", "讀值", "品質狀態", "品質問題", "核對者", "已確認", "備註",
                "split", "種類", "圖檔路徑", "開圖", "標註進度", VERSION_COLUMN, LABEL_VERSION_COLUMN)
IPAD_WIDTHS = {**WIDTHS, IMAGE_COLUMN: 47, "完整文字": 30, "讀值": 20, "備註": 20}
_ALARM = re.compile(r"^E\d{2}$")       # 自製警報碼的格式（generate_m2.py：E07、E12……）
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


def sheet_path(split: str) -> Path:
    return SHEET_DIR / f"影像標註_{split}.xlsx"


def _kind_label(row: dict[str, Any]) -> str:
    label = KIND_LABELS[row["kind"]]
    if row["kind"] == "negative":
        label += f"：{NEGATIVE_LABELS.get(row.get('negative_kind'), row.get('negative_kind'))}"
        if row.get("synthetic") is False:
            label += "（實拍）"
    return label


def _not_ready(row: dict[str, Any], module_dir: Path, repeated: dict[str, str]) -> str | None:
    """這張為什麼還不能確認；可以確認回 None。轉回時以 labels.jsonl 當下的狀態判斷（不看核對表上的文字）。"""
    if row["kind"] == "phone_recapture" and not is_labeled(row):
        return "螢幕範圍還沒標" if find_photo(module_dir, row) else "還沒拍"
    if row.get("file_status") != "ready":
        return "照片還沒標" if find_photo(module_dir, row) else "還沒拍"
    if row["image_id"] in repeated:
        return f"重複圖（跟 {repeated[row['image_id']]} 一樣），要換實拍"
    return None


def _progress(row: dict[str, Any], module_dir: Path, repeated: dict[str, str]) -> str:
    """核對表「標註進度」欄的提示文字（只是顯示；能不能確認由 _not_ready 判斷）。"""
    reason = _not_ready(row, module_dir, repeated)
    if reason:
        return reason
    if review_is_stale(row, module_dir):
        return "核對後照片或標註改過，要重新核對（填 V 再轉回）"
    if row["ground_truth"].get("screen_region_status") == NOT_FULLY_VISIBLE:
        return "可以核對（沒有完整四角：螢幕沒有完整拍進照片，人工框選不能用）"
    return "可以核對"


def _readings_cell(readings: list[dict[str, Any]]) -> str:
    return "；".join(reading_text(reading) for reading in readings)


def _link_target(module_dir: Path, row: dict[str, Any], sheet_dir: Path) -> str | None:
    """
    「開圖」連結的目標：相對於核對表的路徑（例如 ../images/clean/m2_clean_001.png），
    不寫死 F 槽這種路徑，換電腦、Mac 也能開。圖還沒拍的沒有連結。
    """
    path = module_dir / row["file_path"]
    if row.get("file_status") != "ready" or not path.is_file():
        return None
    return Path(os.path.relpath(path, sheet_dir)).as_posix()


# ---------- 轉出 ----------

def to_sheet_row(row: dict[str, Any], module_dir: Path, repeated: dict[str, str]) -> dict[str, str]:
    truth = row["ground_truth"]
    review = row["manual_review"]
    return {
        "圖片編號": row["image_id"],
        "split": row["split"],
        "種類": _kind_label(row),
        "圖檔路徑": row["file_path"],
        "開圖": "開圖" if row.get("file_status") == "ready" and (module_dir / row["file_path"]).is_file() else "",
        "標註進度": _progress(row, module_dir, repeated),
        "品質狀態": row["quality_status"],
        "品質問題": "、".join(row.get("quality_issues") or []),
        "完整文字": truth.get("normalized_text") or "",
        "警報碼": truth.get("alarm_code") or "",
        "讀值": _readings_cell(truth.get("readings") or []),
        "核對者": review.get("reviewer") or "",
        "已確認": "V" if review.get("status") == "approved" and not review_is_stale(row, module_dir) else "",
        "備註": review.get("notes") or "",
    }


def export_sheet(labels: Path, split: str, output: Path) -> int:
    """把某個 split 寫成核對表；檔案已經存在就不覆蓋（免得蓋掉你核對到一半的內容）。回傳筆數。"""
    if output.exists():
        raise FileExistsError(f"{output.name} 已經存在，不覆蓋。要重新轉出，請先把舊檔改名或刪掉")
    rows = load_rows(labels)
    repeated = duplicates(rows, labels.parent)
    split_rows = [row for row in rows if row["split"] == split]
    sheet_rows = [_with_versions(row, labels.parent, repeated) for row in split_rows]
    links = {(index, "開圖"): target for index, row in enumerate(split_rows)
             if (target := _link_target(labels.parent, row, output.parent))}
    _prepare_dir(output)
    xlsx.write_workbook(output, COLUMNS + (VERSION_COLUMN, LABEL_VERSION_COLUMN), sheet_rows, sheet_name=split,
                        widths=WIDTHS, choices=CHOICES, links=links, hidden=(VERSION_COLUMN, LABEL_VERSION_COLUMN))
    return len(sheet_rows)


def export_ipad_sheet(labels: Path, output: Path) -> int:
    """
    60 張乾淨合成圖（三個 split 都有）放同一個檔案，圖嵌在「圖片」欄，圖上畫出螢幕範圍、文字框與讀值框。
    不覆蓋已經存在的檔案。回傳筆數。
    """
    if output.exists():
        raise FileExistsError(f"{output.name} 已經存在，不覆蓋。要重新轉出，請先把舊檔改名或刪掉")
    rows = load_rows(labels)
    repeated = duplicates(rows, labels.parent)
    clean = [row for row in rows if row["kind"] == "clean_generated"]
    sheet_rows = [{**_with_versions(row, labels.parent, repeated), IMAGE_COLUMN: ""} for row in clean]
    images = {index: overlay.draw_labels((labels.parent / row["file_path"]).read_bytes(), row["ground_truth"])
              for index, row in enumerate(clean)}
    _prepare_dir(output)
    xlsx.write_workbook(output, IPAD_COLUMNS, sheet_rows, sheet_name="乾淨圖", widths=IPAD_WIDTHS, choices=CHOICES,
                        hidden=("開圖", VERSION_COLUMN, LABEL_VERSION_COLUMN), images=images, image_column=IMAGE_COLUMN)
    return len(sheet_rows)


def _prepare_dir(output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    ignore = SHEET_DIR / ".gitignore"
    if output.parent == SHEET_DIR and (not ignore.exists() or ignore.read_text(encoding="utf-8") != SHEET_GITIGNORE):
        ignore.write_text(SHEET_GITIGNORE, encoding="utf-8")


def _fingerprint(sheet: dict[str, str]) -> str:
    values = [" ".join((sheet.get(column) or "").split()) for column in EDITABLE_COLUMNS]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _with_version(sheet: dict[str, str]) -> dict[str, str]:
    return {**sheet, VERSION_COLUMN: _fingerprint(sheet)}


def _with_versions(row: dict[str, Any], module_dir: Path, repeated: dict[str, str]) -> dict[str, str]:
    """轉出的一列：可以改的欄位的版本（判斷有沒有動過）＋這張照片與標註的版本（V 只能核准這一版）。"""
    return {**_with_version(to_sheet_row(row, module_dir, repeated)), LABEL_VERSION_COLUMN: review_fingerprint(row, module_dir)}


# ---------- 轉回 ----------

def read_sheet(path: Path) -> tuple[list[dict[str, str]], str]:
    """讀核對表：.xlsx 直接讀；舊版的 CSV 先試 UTF-8（Excel 的「CSV UTF-8」），不行再試 Big5（Excel 預設另存的 CSV）。"""
    if path.suffix.lower() == ".xlsx":
        return xlsx.read_rows(path), "xlsx"
    for encoding in ("utf-8-sig", "cp950"):
        try:
            with path.open(encoding=encoding, newline="") as handle:
                return list(csv.DictReader(handle)), encoding
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{path.name} 不是 UTF-8 也不是 Big5，{SAVE_AS_HINT}")


def _issues(cell: str, problems: list[str]) -> list[str]:
    issues = []
    for issue in (part.strip().lower() for part in re.split(r"[、,，;；\s]+", cell or "") if part.strip()):
        if issue not in QUALITY_ISSUES:
            problems.append(f"品質問題「{issue}」要是 {'、'.join(QUALITY_ISSUES)} 其中之一")
        elif issue not in issues:
            issues.append(issue)
    return issues


def _readings(cell: str, before: list[dict[str, Any]], problems: list[str]) -> list[dict[str, Any]]:
    """「SAT 12.4 C；OAD 35 %」→ readings。bbox 跟著名稱沿用原本的。"""
    by_name = {reading["name"]: reading for reading in before}
    readings = []
    for part in (part.strip() for part in re.split(r"[；;\n]+", cell or "") if part.strip()):
        tokens = part.split()
        if len(tokens) != 3 or not _NUMBER.match(tokens[1]):
            problems.append(f"讀值「{part}」要寫成「名稱 數值 單位」，例如「SAT 12.4 C」")
            continue
        name, value, unit = tokens[0].upper(), tokens[1], tokens[2]
        if name not in by_name:
            problems.append(f"讀值「{name}」原本沒有，照片裡的位置對不上；只能改數值和單位")
            continue
        if any(reading["name"] == name for reading in readings):
            problems.append(f"讀值「{name}」重複了")
            continue
        reading = dict(by_name[name])
        reading.update({"value": float(value) if "." in value else int(value), "unit": unit})
        readings.append(reading)
    return readings


def apply_sheet_row(row: dict[str, Any], sheet: dict[str, str], module_dir: Path,
                    repeated: dict[str, str]) -> tuple[dict[str, Any], list[str]]:
    """把核對表的一列套回 labels.jsonl 的一筆。回傳更新後的資料和問題（有問題就不套用）。"""
    problems: list[str] = []
    current = to_sheet_row(row, module_dir, repeated)
    for column in LOCKED_COLUMNS:
        if (sheet.get(column) or "").strip() != current[column]:
            problems.append(f"「{column}」不能改")

    status = (sheet.get("品質狀態") or "").strip().lower()
    allowed = QUALITY_STATUSES + ((row["quality_status"],) if row["quality_status"] not in QUALITY_STATUSES else ())
    if status not in allowed:
        problems.append(f"品質狀態「{status}」要是 {'、'.join(QUALITY_STATUSES)} 其中之一")
    issues = _issues(sheet.get("品質問題", ""), problems)
    text = " ".join((sheet.get("完整文字") or "").split())
    alarm = (sheet.get("警報碼") or "").strip().upper() or None
    if alarm in ("NONE", "NULL"):
        alarm = None
    if alarm and not _ALARM.match(alarm):
        problems.append(f"警報碼「{alarm}」要像 E07 這樣（E 加兩位數字）；沒有就留空白")
    truth = row["ground_truth"]
    readings = _readings(sheet.get("讀值", ""), truth.get("readings") or [], problems)

    # docs/02 第 5.3 節：不可讀或無關的圖不輸出警報碼與讀值
    if status in ("needs_recapture", "unrelated") and (alarm or readings):
        problems.append(f"品質狀態是 {status} 時，警報碼和讀值要空白")
    # 前後要對得起來：畫面上寫 ALARM E07，警報碼就要是 E07；讀值要出現在完整文字裡
    shown = re.search(r"\bALARM (\S+)", text)
    if shown and (shown.group(1) if shown.group(1) != "NONE" else None) != alarm:
        problems.append(f"完整文字寫「ALARM {shown.group(1)}」，跟警報碼「{alarm or '空白'}」不一致")
    for reading in readings:
        if reading_text(reading) not in text:
            problems.append(f"讀值「{reading_text(reading)}」沒有出現在完整文字裡")

    confirmed = (sheet.get("已確認") or "").strip().lower() in CONFIRMED
    reviewer = (sheet.get("核對者") or "").strip()
    if confirmed:
        if not reviewer:
            problems.append("已確認的要填核對者")
        reason = _not_ready(row, module_dir, repeated)
        if reason:
            problems.append(f"這張{reason}，還不能確認")
        exported = (sheet.get(LABEL_VERSION_COLUMN) or "").strip()
        if not exported:
            problems.append(f"核對表沒有「{LABEL_VERSION_COLUMN}」（這個功能之前轉出的舊表），不知道核對的是哪一版，請重新轉出再核對")
        elif exported != review_fingerprint(row, module_dir):
            problems.append("轉出核對表後照片或標註又改過，舊表的 V 不能核准，請重新轉出再核對")
        if status not in QUALITY_STATUSES:
            problems.append("品質狀態還沒填，不能確認")
    if problems:
        return row, problems

    updated = copy_row(row)
    updated["quality_status"] = status
    updated["quality_issues"] = issues
    new_truth = updated["ground_truth"]
    new_truth["normalized_text"] = text
    new_truth["alarm_code"] = alarm
    new_truth["readings"] = readings
    review = updated["manual_review"]
    review["reviewer"] = reviewer or None
    review["notes"] = (sheet.get("備註") or "").strip() or None
    # 只有填了「已確認」的才 approved；沒填的（包括原本 approved 的）一律退回 pending，要重新確認。
    # 確認時記下這一版（照片＋標註）；原本確認的是別一版（或沒有版本），舊確認移到 history、時間用現在的
    if confirmed:
        version = review_fingerprint(updated, module_dir)
        if review.get("status") != "approved" or review.get("fingerprint") != version:
            if review.get("status") == "approved":
                review["history"] = [*(review.get("history") or []),
                                     {"status": "approved", "reviewer": row["manual_review"].get("reviewer"),
                                      "reviewed_at": review.get("reviewed_at"), "fingerprint": review.get("fingerprint"),
                                      "reset_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                                      "reason": "用核對表重新確認目前這一版"}]
            review["reviewed_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        review["status"] = "approved"
        review["fingerprint"] = version
    else:
        review["status"] = "pending"
        review["reviewed_at"] = None
        review.pop("fingerprint", None)
    return updated, []


def import_sheets(paths: list[Path], labels: Path) -> tuple[int, int, list[str], list[str]]:
    """
    把核對表轉回 labels.jsonl。有任何一列看不懂就整批不寫入。
    回傳 (更新張數, 已確認張數, 問題, 提醒)。提醒不擋寫入，例如改了完整文字但文字框的字沒跟著改。
    """
    rows = load_rows(labels)
    module_dir = labels.parent
    repeated = duplicates(rows, module_dir)
    by_id = {row["image_id"]: index for index, row in enumerate(rows)}
    problems: list[str] = []
    notices: list[str] = []
    updated = 0
    for path in paths:
        sheet_rows, _ = read_sheet(path)
        header = sheet_rows[0] if sheet_rows else {}
        missing_columns = set(COLUMNS) - set(header or COLUMNS)
        if missing_columns and any("\t" in column for column in header):
            problems.append(f"{path.name} 被存成 Tab 分隔（Excel 的「文字檔」），{SAVE_AS_HINT}")
            continue
        if missing_columns:
            problems.append(f"{path.name} 少了欄位：{'、'.join(sorted(missing_columns))}")
            continue
        for sheet in sheet_rows:
            image_id = (sheet.get("圖片編號") or "").strip()
            if image_id not in by_id:
                problems.append(f"{path.name}：找不到圖片編號「{image_id}」")
                continue
            before = rows[by_id[image_id]]
            version = (sheet.get(VERSION_COLUMN) or "").strip()
            if version and _fingerprint(sheet) == version:
                # 轉出後沒動過這一列：不寫回，別份核對表確認過的才不會被退回 pending。不能改的欄位還是要檢查
                current = to_sheet_row(before, module_dir, repeated)
                problems += [f"{image_id}：「{column}」不能改" for column in LOCKED_COLUMNS
                             if (sheet.get(column) or "").strip() != current[column]]
                continue
            new_row, row_problems = apply_sheet_row(before, sheet, module_dir, repeated)
            problems += [f"{image_id}：{problem}" for problem in row_problems]
            if row_problems:
                continue
            regions = before["ground_truth"].get("text_regions") or before["ground_truth"].get("reference_text_regions")
            if (new_row["ground_truth"]["normalized_text"] != before["ground_truth"].get("normalized_text")
                    and regions):
                notices.append(f"{image_id}：改了完整文字，但每段文字框（text_regions）的字沒有跟著改，請在備註寫原因")
            rows[by_id[image_id]] = new_row
            updated += 1
    if problems:
        return 0, 0, problems, []
    save_rows(labels, rows)
    approved = sum(row["manual_review"]["status"] == "approved" for row in rows)
    return updated, approved, [], notices


def main() -> int:
    parser = argparse.ArgumentParser(description="M2 影像標註核對表")
    sub = parser.add_subparsers(dest="command", required=True)
    export = sub.add_parser("export", help="轉出核對表到 data_factory/releases/draft-v001/m2/review/")
    export.add_argument("--split", action="append", help="只轉出某個 split（可以重複）")
    export.add_argument("--labels", type=Path, default=LABELS, help="labels.jsonl（預設 draft-v001；新批次用 acceptance-v002 的）")
    export.add_argument("--out", type=Path, default=None, help="核對表放哪個資料夾（預設那份 labels.jsonl 旁邊的 review/）")
    sub.add_parser("ipad", help=f"60 張乾淨圖的 iPad 版（圖嵌在表格裡）→ review/{IPAD_SHEET}")
    imp = sub.add_parser("import", help="核對完轉回 labels.jsonl")
    imp.add_argument("sheets", nargs="+", type=Path)
    imp.add_argument("--labels", type=Path, default=LABELS, help="要轉回的 labels.jsonl（預設 draft-v001）")
    args = parser.parse_args()

    if args.command == "ipad":
        output = SHEET_DIR / IPAD_SHEET
        try:
            count = export_ipad_sheet(LABELS, output)
        except FileExistsError as error:
            print(error)
            return 1
        print(f"乾淨圖：{count} 張 → {output}")
        return 0

    if args.command == "export":
        splits = args.split or (SPLITS if args.labels == LABELS else
                                sorted({row["split"] for row in load_rows(args.labels)}))
        for split in splits:
            output = (args.out or args.labels.parent / "review") / f"影像標註_{split}.xlsx"
            try:
                count = export_sheet(args.labels, split, output)
            except FileExistsError as error:
                print(error)
                continue
            print(f"{split}：{count} 張 → {output}")
        return 0

    updated, approved, problems, notices = import_sheets(args.sheets, args.labels)
    if problems:
        print("有看不懂或前後矛盾的地方，這次全部沒有寫入，改好後再轉一次：", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    for notice in notices:
        print(f"提醒：{notice}")
    print(f"更新 {updated} 張；labels.jsonl 目前已確認 {approved} / {len(load_rows(args.labels))} 張")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
