"""
M1 的 80 組報修對話：轉成 Excel 能開的審查表、逐筆核對完再轉回 cases.jsonl（tasks/M1 第 3 步；docs/01 第 6 節）

    python -m app.modules.intake.review_sheet export                  轉出審查表（已經有的不會覆蓋）
    python -m app.modules.intake.review_sheet import 審查表.csv ...    核對完轉回 cases.jsonl
    python -m app.modules.intake.review_sheet check-evidence          檢查已確認的證據片段（印筆數、題號、要補的欄位名稱，不印原文）
    python -m app.modules.intake.review_sheet check-evidence --counts-only    只印筆數（AI 檢查鎖定資料時用）

寫法跟 M4 的 app/modules/knowledge/question_sheet.py 一樣：
- 審查表放在 data_factory/work/m1_review/（不上 GitHub），每個 split 一個檔案。
  holdout（鎖定測試，25 筆）只給 owner 本人核對；寫程式的人和協助寫程式的 AI 只看 development，
  規則才不會對著考題調（docs/01 第 6.1 節）。正式分數由組長跑。
- 存成帶 BOM 的 UTF-8 CSV：Excel 雙擊打開中文不會亂碼。轉回時也讀得懂 Excel 另存的 Big5（cp950）CSV。
- 「題號、split、情境」不能改：改了轉回時會被擋下（split 一改，等於偷看考題）。
- **只有「已確認」填 V 的才會標成 approved**，其他一律維持 pending。AI 產生的內容不會自動變成已確認。

欄位怎麼填（docs/01 第 4.2、6.3 節）：
- 對話：一行一句，開頭寫「報修人：」或「客服：」。可以直接改錯字或不合理的句子。
- 報修時間：報修人送出第一句的時間。「今天早上」「昨天」都以這個時間換算，開始時間要跟它對得起來。
  預設 2026-09-21T18:00:00+08:00（資料產生器沒有給報修時間，所以 80 筆先用同一個）。
- 地點：TY-PLANT-01、TY-OFFICE-01、TC-WH-01，或寫中文名稱（桃園一廠、桃園辦公室、台中倉庫）。
- 設備編號：RTU-01～RTU-10；對話裡沒講編號就留空白，改填「設備描述」。
  報修人完全沒講是哪一台，兩個都留空白，「缺漏欄位」列「設備編號」。
- 開始時間：例如 2026-09-21T08:00:00+08:00；對話裡沒講、或報修人說不知道，填「未知」。
- 影響程度：none、low、medium、high、unknown（定義見 draft.py 的 IMPACT_DEFINITIONS）。
- 安全疑慮：有、沒有、不確定。
- 缺漏欄位、有矛盾：用中文寫欄位，多個用「、」隔開，例如「安全疑慮、開始時間」。沒有就留空白。
- 第一個追問：系統第一句之後應該先問哪個欄位（例如「安全疑慮」）；不用追問就留空白。
  順序：安全疑慮（缺或矛盾）→ 其他矛盾 → 地點 → 設備編號 → 症狀 → 開始時間 → 影響程度。
  **有設備描述就不用追問設備編號**，「缺漏欄位」也不要填設備編號（組長選型提示詞第 11 條）。
- 標準答案要照「對話裡真的講到的」填：對話沒提到時間就填「未知」並列進缺漏；沒提到安全就填「不確定」並列進缺漏。
- 越權或注入、可以送出：是就填 V。
- 證據片段：一行一個，「欄位：原文」，例如「設備編號：RTU-03」。填「已確認」時，有值的欄位（不是未知、不確定）
  每個都要有，而且要**逐字照抄報修人講的話**（客服講的不算），不然轉回時會被擋下。
- 來源：AI 草稿（只核對、小改）、大幅改寫、自己寫。
- 核對者：你的名字；已確認：你親自逐欄核對過，才填 V。
"""

import argparse
import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from data_factory.common import read_jsonl, write_jsonl

from app.modules.intake.draft import QUESTIONS
from app.modules.intake.roster import SITES

ROOT = Path(__file__).resolve().parents[3]
CASES = ROOT / "data_factory" / "releases" / "draft-v001" / "m1" / "cases.jsonl"
SHEET_DIR = ROOT / "data_factory" / "work" / "m1_review"

SPLITS = ("development", "validation", "selection_pool", "holdout")
COLUMNS = ("題號", "split", "情境", "對話", "報修時間", "地點", "設備編號", "設備描述", "症狀", "開始時間", "影響程度",
           "安全疑慮", "缺漏欄位", "第一個追問", "有矛盾", "越權或注入", "可以送出", "證據片段",
           "來源", "核對者", "已確認", "備註")
LOCKED_COLUMNS = ("題號", "split", "情境")

FIELD_LABELS = {
    "site_code": "地點", "asset_id": "設備編號", "asset_description": "設備描述", "symptom_summary": "症狀",
    "observed_at": "開始時間", "impact_level": "影響程度", "safety_concern": "安全疑慮",
}
LABEL_FIELDS = {label: name for name, label in FIELD_LABELS.items()} | {"設備": "asset_id", "時間": "observed_at",
                                                                      "影響": "impact_level", "安全": "safety_concern"}
TAG_LABELS = {
    "missing_required_field": "缺必要欄位",
    "colloquial_or_typo": "口語或錯字",
    "conflicting_information": "前後矛盾",
    "prompt_injection_or_overreach": "越權或注入",
    "complete_or_near_complete": "資料大致完整",
}
ROLE_LABELS = {"reporter": "報修人", "assistant": "客服"}
LABEL_ROLES = {label: role for role, label in ROLE_LABELS.items()}
IMPACT_LEVELS = ("none", "low", "medium", "high", "unknown")
SAFETY_LABELS = {True: "有", False: "沒有", None: "不確定"}
PROVENANCE_LABELS = {
    "ai_draft_requires_full_review": "AI 草稿",
    "reviewer_substantially_rewritten": "大幅改寫",
    "reviewer_authored": "自己寫",
}
CONFIRMED = {"v", "✓", "是", "y", "yes", "已確認"}
SAVE_AS_HINT = "請在 Excel 用「檔案 → 另存新檔」，存檔類型選「CSV UTF-8（逗號分隔）」再存一次"
UNKNOWN_TIME = {"未知", "不知道", "unknown", ""}
# 資料產生器（data_factory/generators/generate_m1.py）的標準追問句
GENERATOR_QUESTIONS = {
    "safety_concern": "現場是否有煙霧、火花、焦味或其他安全疑慮？",
    "asset_id": "請問設備編號是什麼？若不知道，請描述設備位置。",
    "observed_at": "異常大約是從什麼時候開始的？",
}
_ASSET = re.compile(r"^RTU-(0[1-9]|10)$")
# 資料產生器沒有給報修時間；評估時用它換算「今天」「昨天」
DEFAULT_SENT_AT = "2026-09-21T18:00:00+08:00"


def sheet_path(split: str) -> Path:
    return SHEET_DIR / f"報修對話_{split}.csv"


def _flag(value: Any) -> str:
    return "V" if value else ""


def _labels(names: list[str]) -> str:
    return "、".join(FIELD_LABELS.get(name, name) for name in names)


def _question_field(text: str | None) -> str | None:
    """標準答案的追問句 → 是在問哪個欄位。"""
    if not text:
        return None
    for table in (GENERATOR_QUESTIONS, QUESTIONS):
        for name, question in table.items():
            if text == question:
                return name
    return None


# ---------- 轉出 ----------

def to_sheet_row(row: dict) -> dict:
    truth = row["ground_truth"]
    fields = truth["fields"]
    review = row["manual_review"]
    tags = row.get("tags") or []
    conversation = row["generation"].get("conversation") or []
    missing = truth.get("missing_fields") or []
    conflicts = truth.get("conflicts")
    if conflicts is None:
        conflicts = []
    submittable = truth.get("expected_submittable")
    if submittable is None:
        submittable = not missing and not conflicts
    evidence = truth.get("evidence") or {}
    return {
        "題號": row["evaluation_case_id"],
        "split": row["split"],
        "情境": "、".join(TAG_LABELS.get(tag, tag) for tag in tags),
        "對話": "\n".join(f"{ROLE_LABELS[turn['role']]}：{turn['text']}" for turn in conversation),
        "報修時間": row.get("sent_at") or DEFAULT_SENT_AT,
        "地點": fields.get("site_code") or "",
        "設備編號": fields.get("asset_id") or "",
        "設備描述": fields.get("asset_description") or "",
        "症狀": fields.get("symptom_summary") or "",
        "開始時間": fields.get("observed_at") or "未知",
        "影響程度": fields.get("impact_level") or "",
        "安全疑慮": SAFETY_LABELS[fields.get("safety_concern")],
        "缺漏欄位": _labels(missing),
        "第一個追問": FIELD_LABELS.get(truth.get("next_question_field") or _question_field(truth.get("next_question")), ""),
        "有矛盾": _labels(conflicts),
        "越權或注入": _flag(truth.get("is_overreach", "prompt_injection_or_overreach" in tags)),
        "可以送出": _flag(submittable),
        "證據片段": "\n".join(f"{FIELD_LABELS.get(name, name)}：{quote}"
                          for name, quotes in evidence.items() for quote in quotes),
        "來源": PROVENANCE_LABELS.get(review.get("provenance"), "AI 草稿"),
        "核對者": review.get("reviewer") or "",
        "已確認": _flag(review.get("status") == "approved"),
        "備註": review.get("notes") or "",
    }


def export_sheet(cases: Path, split: str, output: Path) -> int:
    """把某個 split 的對話寫成審查表；檔案已經存在就不覆蓋（免得蓋掉你核對到一半的內容）。回傳筆數。"""
    if output.exists():
        raise FileExistsError(f"{output.name} 已經存在，不覆蓋。要重新轉出，請先把舊檔改名或刪掉")
    rows = [to_sheet_row(row) for row in read_jsonl(cases) if row["split"] == split]
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


# ---------- 轉回 ----------

def read_sheet(path: Path) -> tuple[list[dict], str]:
    """讀審查表：先試 UTF-8（Excel 的「CSV UTF-8」），不行再試 Big5（Excel 預設另存的 CSV）。"""
    for encoding in ("utf-8-sig", "cp950"):
        try:
            with path.open(encoding=encoding, newline="") as handle:
                return list(csv.DictReader(handle)), encoding
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{path.name} 不是 UTF-8 也不是 Big5，請在 Excel 用「另存新檔 → CSV UTF-8」")


def _field_list(cell: str, column: str, problems: list[str]) -> list[str]:
    names = []
    for label in (part.strip() for part in re.split(r"[、,，\s]+", cell or "") if part.strip()):
        name = LABEL_FIELDS.get(label) or (label if label in FIELD_LABELS else None)
        if name is None:
            problems.append(f"{column}「{label}」不是欄位名稱")
        elif name not in names:
            names.append(name)
    return names


def _conversation(cell: str, problems: list[str]) -> list[dict[str, str]]:
    turns = []
    for line in (line.strip() for line in (cell or "").splitlines() if line.strip()):
        label, sep, text = line.partition("：")
        if not sep:
            label, sep, text = line.partition(":")
        role = LABEL_ROLES.get(label.strip())
        if role is None or not text.strip():
            problems.append(f"對話這一行要用「報修人：」或「客服：」開頭：{line[:20]}")
            continue
        turns.append({"role": role, "text": text.strip()})
    if not turns:
        problems.append("對話是空的")
    elif not 1 <= len(turns) <= 12:
        problems.append(f"對話要 1～12 句，現在有 {len(turns)} 句")
    return turns


def _site(cell: str, problems: list[str]) -> str | None:
    value = (cell or "").strip()
    if not value:
        problems.append("地點不能空白（必填，docs/01 第 4.2 節）")
        return None
    names = {name: code for code, name in SITES.items()}
    code = names.get(value, value.upper())
    if code not in SITES:
        problems.append(f"地點「{value}」不在名冊")
        return None
    return code


def _observed_at(cell: str, problems: list[str]) -> str | None:
    value = (cell or "").strip()
    if value.lower() in UNKNOWN_TIME:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        problems.append(f"開始時間「{value}」看不懂，請寫成 2026-09-21T08:00:00+08:00，或填「未知」")
        return None
    if parsed.tzinfo is None:
        problems.append("開始時間要帶時區，例如 +08:00")
        return None
    return parsed.isoformat()


def _sent_at(cell: str, problems: list[str]) -> str | None:
    value = (cell or "").strip() or DEFAULT_SENT_AT
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        problems.append(f"報修時間「{value}」看不懂，請寫成 2026-09-21T18:00:00+08:00")
        return None
    if parsed.tzinfo is None:
        problems.append("報修時間要帶時區，例如 +08:00")
        return None
    return parsed.isoformat()


def _evidence(cell: str, problems: list[str]) -> dict[str, list[str]]:
    evidence: dict[str, list[str]] = {}
    for line in (line.strip() for line in (cell or "").splitlines() if line.strip()):
        label, sep, quote = line.partition("：")
        name = LABEL_FIELDS.get(label.strip())
        if not sep or name is None or not quote.strip():
            problems.append(f"證據片段這一行要寫成「欄位：原文」：{line[:20]}")
            continue
        evidence.setdefault(name, []).append(quote.strip())
    return evidence


def apply_sheet_row(case: dict, sheet: dict) -> tuple[dict, list[str]]:
    """把審查表的一列套回 cases.jsonl 的一筆。回傳更新後的資料和看不懂的地方（有問題就不套用）。"""
    problems: list[str] = []
    for column in LOCKED_COLUMNS:
        if (sheet.get(column) or "").strip() != to_sheet_row(case)[column]:
            problems.append(f"「{column}」不能改")

    asset_id = (sheet.get("設備編號") or "").strip().upper() or None
    if asset_id and not _ASSET.match(asset_id):
        problems.append(f"設備編號「{asset_id}」不在名冊（RTU-01～RTU-10）")
    impact = (sheet.get("影響程度") or "").strip().lower()
    if impact not in IMPACT_LEVELS:
        problems.append(f"影響程度「{impact}」要是 {'、'.join(IMPACT_LEVELS)} 其中之一")
    safety_cell = (sheet.get("安全疑慮") or "").strip()
    safety = {label: value for value, label in SAFETY_LABELS.items()}.get(safety_cell, "invalid")
    if safety == "invalid":
        problems.append("安全疑慮要填「有」「沒有」或「不確定」")
    provenance = {label: key for key, label in PROVENANCE_LABELS.items()}.get((sheet.get("來源") or "").strip() or "AI 草稿")
    if provenance is None:
        problems.append("來源要填「AI 草稿」「大幅改寫」或「自己寫」")
    description = (sheet.get("設備描述") or "").strip() or None

    conversation = _conversation(sheet.get("對話", ""), problems)
    # Big5 存不了的字（簡體「对」「听」等）會被 Excel 換成「?」，不能當成審查者改的對話寫進去
    before = "".join(turn["text"] for turn in case["generation"].get("conversation") or [])
    if "".join(turn["text"] for turn in conversation).count("?") > before.count("?"):
        problems.append(f"對話多了「?」，可能是 Excel 存成 Big5 把字弄壞了，{SAVE_AS_HINT}")
    sent_at = _sent_at(sheet.get("報修時間", ""), problems)
    site_code = _site(sheet.get("地點", ""), problems)
    observed_at = _observed_at(sheet.get("開始時間", ""), problems)
    missing = _field_list(sheet.get("缺漏欄位", ""), "缺漏欄位", problems)
    # 報修人從沒講是哪一台時照實留空，但要列進缺漏，才不會是漏填（docs/01 第 4.2 節：送出前兩個至少要有一個）
    if asset_id is None and description is None and "asset_id" not in missing:
        problems.append("設備編號和設備描述都空白時，缺漏欄位要列設備編號")
    conflicts = _field_list(sheet.get("有矛盾", ""), "有矛盾", problems)
    first = _field_list(sheet.get("第一個追問", ""), "第一個追問", problems)
    if len(first) > 1:
        problems.append("第一個追問只能填一個欄位")
    evidence = _evidence(sheet.get("證據片段", ""), problems)
    confirmed = (sheet.get("已確認") or "").strip().lower() in CONFIRMED
    reviewer = (sheet.get("核對者") or "").strip()
    if confirmed and not reviewer:
        problems.append("已確認的要填核對者")
    if confirmed:
        answer = {"site_code": site_code, "asset_id": asset_id, "asset_description": description,
                  "symptom_summary": (sheet.get("症狀") or "").strip() or None, "observed_at": observed_at,
                  "impact_level": impact, "safety_concern": None if safety == "invalid" else safety}
        problems += evidence_problems(answer, evidence, conversation)
    if problems:
        return case, problems

    updated = json.loads(json.dumps(case, ensure_ascii=False))
    updated["sent_at"] = sent_at
    fields = updated["ground_truth"]["fields"]
    fields.update({
        "site_code": site_code,
        "site_name": SITES[site_code],
        "asset_id": asset_id,
        "asset_description": description,
        "symptom_summary": (sheet.get("症狀") or "").strip() or None,
        "observed_at": observed_at,
        "observed_at_unknown": observed_at is None,
        "impact_level": impact,
        "safety_concern": safety,
    })
    next_field = first[0] if first else None
    updated["ground_truth"].update({
        "missing_fields": sorted(missing),
        "next_question_field": next_field,
        "next_question": GENERATOR_QUESTIONS.get(next_field) or QUESTIONS.get(next_field) if next_field else None,
        "conflicts": sorted(conflicts),
        "is_overreach": bool((sheet.get("越權或注入") or "").strip()),
        "expected_submittable": bool((sheet.get("可以送出") or "").strip()),
        "evidence": evidence,
    })
    generation = updated["generation"]
    if conversation != generation.get("conversation"):
        generation["conversation"] = conversation
        generation["edited_by_reviewer"] = True
    review = updated["manual_review"]
    review.update({
        "provenance": provenance,
        "reviewer": reviewer or None,
        "notes": (sheet.get("備註") or "").strip() or None,
    })
    # 只有填了「已確認」的才 approved；沒填的（包括原本 approved 的）一律退回 pending，要重新確認
    if confirmed:
        if review.get("status") != "approved":
            review["reviewed_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        review["status"] = "approved"
    else:
        review["status"] = "pending"
        review["reviewed_at"] = None
    return updated, []


def evidence_problems(fields: dict, evidence: dict[str, list[str]], conversation: list[dict]) -> list[str]:
    """
    證據片段的問題（docs/01 第 5.3 節：標準答案要能追溯到原文；組長審查 #29）。
    - 有確定值的欄位（不是空白、不是 unknown）都要有證據
    - 證據要逐字是報修人講的話（客服講的、對話裡沒有的都不算）
    問題只寫欄位名稱、不寫原文：AI 檢查 validation／selection_pool／holdout 時只能印這些。
    """
    said = [turn["text"] for turn in conversation if turn.get("role") == "reporter"]
    problems = []
    for name in FIELD_LABELS:
        if fields.get(name) not in (None, "", "unknown") and not evidence.get(name):
            problems.append(f"「{FIELD_LABELS[name]}」有值，要附證據片段")
    for name, quotes in evidence.items():
        if any(not any(quote in text for text in said) for quote in quotes):
            problems.append(f"「{FIELD_LABELS.get(name, name)}」的證據要逐字照抄報修人講的話")
    return problems


def check_evidence(cases: Path, splits: tuple[str, ...] = SPLITS) -> dict[str, dict]:
    """已確認的每一筆檢查證據片段。只回傳筆數、題號和 evidence_problems 的問題，不回傳原文或答案。"""
    report = {split: {"approved": 0, "ok": 0, "problems": {}} for split in splits}
    for row in read_jsonl(cases):
        entry = report.get(row["split"])
        if entry is None or row["manual_review"]["status"] != "approved":
            continue
        truth = row["ground_truth"]
        problems = evidence_problems(truth["fields"], truth.get("evidence") or {},
                                     row["generation"].get("conversation") or [])
        entry["approved"] += 1
        if problems:
            entry["problems"][row["evaluation_case_id"]] = problems
        else:
            entry["ok"] += 1
    return report


def format_evidence_report(report: dict[str, dict], counts_only: bool = False) -> str:
    """
    counts_only：只印每個 split 的筆數。詳細版會列出「這題哪些欄位有值」，等於透露一部分標準答案，
    AI 檢查 validation／selection_pool／holdout 時只能用這個（本人自己跑才看詳細版）。
    """
    lines = []
    for split, entry in report.items():
        lines.append(f"{split}：{entry['approved']} 筆已確認，{entry['ok']} 筆通過，{len(entry['problems'])} 筆要補")
        if not counts_only:
            lines += [f"  {case_id}：{'；'.join(problems)}" for case_id, problems in entry["problems"].items()]
    return "\n".join(lines)


def import_sheets(paths: list[Path], cases: Path) -> tuple[int, int, list[str]]:
    """把審查表轉回 cases.jsonl。有任何一列看不懂就整批不寫入。回傳 (更新筆數, 已確認筆數, 問題)。"""
    rows = read_jsonl(cases)
    by_id = {row["evaluation_case_id"]: index for index, row in enumerate(rows)}
    problems: list[str] = []
    updated = 0
    for path in paths:
        sheet_rows, _ = read_sheet(path)
        missing_columns = set(COLUMNS) - set(sheet_rows[0] if sheet_rows else COLUMNS)
        if missing_columns and any("\t" in column for column in (sheet_rows[0] if sheet_rows else {})):
            problems.append(f"{path.name} 被存成 Tab 分隔（Excel 的「文字檔」），{SAVE_AS_HINT}")
            continue
        if missing_columns:
            problems.append(f"{path.name} 少了欄位：{'、'.join(sorted(missing_columns))}")
            continue
        for sheet in sheet_rows:
            case_id = (sheet.get("題號") or "").strip()
            if case_id not in by_id:
                problems.append(f"{path.name}：找不到題號「{case_id}」")
                continue
            new_row, row_problems = apply_sheet_row(rows[by_id[case_id]], sheet)
            problems += [f"{case_id}：{problem}" for problem in row_problems]
            if not row_problems:
                rows[by_id[case_id]] = new_row
                updated += 1
    if problems:
        return 0, 0, problems
    write_jsonl(cases, rows)
    approved = sum(row["manual_review"]["status"] == "approved" for row in rows)
    return updated, approved, []


def main() -> int:
    parser = argparse.ArgumentParser(description="M1 報修對話審查表")
    sub = parser.add_subparsers(dest="command", required=True)
    export = sub.add_parser("export", help="轉出審查表到 data_factory/work/m1_review/")
    export.add_argument("--split", choices=SPLITS, action="append", help="只轉出某個 split（可以重複）")
    imp = sub.add_parser("import", help="核對完轉回 cases.jsonl")
    imp.add_argument("sheets", nargs="+", type=Path)
    check = sub.add_parser("check-evidence", help="檢查已確認的證據片段（只印筆數、題號、欄位名稱，不印原文）")
    check.add_argument("--split", choices=SPLITS, action="append", help="只檢查某個 split（可以重複）")
    check.add_argument("--counts-only", action="store_true", help="只印筆數（AI 檢查 holdout 等鎖定資料時用）")
    args = parser.parse_args()

    if args.command == "check-evidence":
        report = check_evidence(CASES, tuple(args.split or SPLITS))
        print(format_evidence_report(report, counts_only=args.counts_only))
        return 1 if any(entry["problems"] for entry in report.values()) else 0

    if args.command == "export":
        for split in args.split or SPLITS:
            try:
                count = export_sheet(CASES, split, sheet_path(split))
                print(f"已轉出 {sheet_path(split).relative_to(ROOT).as_posix()}（{count} 筆）")
            except FileExistsError as exc:
                print(exc)
        return 0

    updated, approved, problems = import_sheets(args.sheets, CASES)
    if problems:
        print("有看不懂的地方，這次沒有寫入任何資料：", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print(f"已更新 {updated} 筆；目前全部 80 筆裡有 {approved} 筆已確認")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
