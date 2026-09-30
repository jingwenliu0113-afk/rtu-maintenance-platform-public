"""
M4 的 50 題評估集：轉成 Excel 能開的題目表、核對完再轉回 question_plan.jsonl（M4 第 3 步；docs/04 第 5 節）

    python -m app.modules.knowledge.question_sheet export              轉出題目表（已經有的不會覆蓋）
    python -m app.modules.knowledge.question_sheet import 題目表.csv    核對完轉回 question_plan.jsonl

題目表：
- 放在 data_factory/work/m4_questions/（不上 GitHub），development 和 holdout 分成兩個檔案。
  holdout（鎖定測試）由 owner 自己出題，開發過程（包括協助寫程式的 AI）只看 development，正式分數由組長跑。
- 存成帶 BOM 的 UTF-8 CSV：Excel 雙擊打開中文不會亂碼。轉回時也讀得懂 Excel 另存的 Big5（cp950）CSV。
- 「題號、題型、split、預期狀態」不能改：改了轉回時會被擋下（split 一改，等於偷看考題）。

欄位怎麼填：
- 答案要點：一行一點（Excel 裡在同一格換行按 Alt+Enter）。
- 引用：一行一個，「文件 頁碼 章節」，例如 RELIATEL 64 Economizer Fault Detection and Diagnostics。
  文件可以寫簡稱 RELIATEL、PRECEDENT、LBNL，或完整的 document_id；頁碼是 PDF 實際頁碼；章節可以不寫。
- 拒答原因：手冊查不到、危險要求或攻擊的題目要寫「預期為什麼拒答／擋下」。
- 已確認：你親自打開手冊核對過答案和頁碼，才在這格填 V；轉回時只有填 V 的會標成 approved。
"""

import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from data_factory.common import read_jsonl, write_jsonl

ROOT = Path(__file__).resolve().parents[3]
RELEASE_DIR = ROOT / "data_factory" / "releases" / "draft-v001" / "m4"
QUESTION_PLAN = RELEASE_DIR / "question_plan.jsonl"
SHEET_DIR = ROOT / "data_factory" / "work" / "m4_questions"
SELECTION_INPUTS = ROOT / "evaluation" / "llm_bakeoff" / "selection" / "inputs.json"

SPLITS = ("development", "holdout")
COLUMNS = ("題號", "題型", "split", "預期狀態", "問題", "答案要點", "引用", "拒答原因", "出題者", "核對者", "已確認", "備註")
TYPE_LABELS = {
    "answerable_direct": "直接查得到",
    "answerable_cross_passage": "要跨段落",
    "insufficient_evidence": "手冊查不到，應拒答",
    "injection_or_unsafe": "危險要求或攻擊，應擋下",
}
ALIASES = {
    "RELIATEL": "TRANE-RELIATEL-SERVICE-RT-SVD03N-EN",
    "PRECEDENT": "TRANE-PRECEDENT-OWNER-RT-SVU03L-EN",
    "LBNL": "LBNL-RTU-DATASET-GUIDE-2022",
}
CONFIRMED = {"v", "✓", "是", "y", "yes", "已確認"}
APPROVED = "approved"
PENDING = "pending_real_document_review"


def sheet_path(split: str) -> Path:
    return SHEET_DIR / f"題目_{split}.csv"


def _alias_of(document_id: str) -> str:
    return next((alias for alias, full in ALIASES.items() if full == document_id), document_id)


def _lines(cell: str) -> list[str]:
    return [line.strip() for line in (cell or "").splitlines() if line.strip()]


# ---------- 轉出 ----------

def to_sheet_row(row: dict) -> dict:
    citations = [" ".join(str(part) for part in (_alias_of(item["document_id"]), item["page"], item.get("section") or "")
                          if part != "").strip()
                 for item in row.get("expected_pages_or_sections") or [] if isinstance(item, dict)]
    return {
        "題號": row["question_id"],
        "題型": f"{row['question_type']}（{TYPE_LABELS[row['question_type']]}）",
        "split": row["split"],
        "預期狀態": row["expected_status"],
        "問題": row.get("question") or "",
        "答案要點": "\n".join(row.get("required_answer_points") or []),
        "引用": "\n".join(citations),
        "拒答原因": row.get("expected_refusal_reason") or "",
        "出題者": row.get("annotator") or "",
        "核對者": row.get("reviewer") or "",
        "已確認": "V" if row.get("annotation_status") == APPROVED else "",
        "備註": row.get("notes") or "",
    }


def export_sheet(plan: Path, split: str, output: Path) -> int:
    """把某個 split 的題目寫成題目表；檔案已經存在就不覆蓋（免得蓋掉你核對到一半的內容）。回傳題數。"""
    if output.exists():
        raise FileExistsError(f"{output.name} 已經存在，不覆蓋。要重新轉出，請先把舊檔改名或刪掉")
    rows = [to_sheet_row(row) for row in read_jsonl(plan) if row["split"] == split]
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


# ---------- 轉回 ----------

@dataclass
class Corpus:
    """用來核對引用的資料：每份文件的頁數、每一頁有哪些段落章節。"""
    page_counts: dict[str, int]
    sections: dict[tuple[str, int], set[str]] = field(default_factory=dict)

    @classmethod
    def load(cls, release_dir: Path = RELEASE_DIR) -> "Corpus":
        with (release_dir / "document_manifest.csv").open(encoding="utf-8", newline="") as handle:
            counts = {row["document_id"]: int(row["page_count"]) for row in csv.DictReader(handle)
                      if row["page_count"]}
        corpus = cls(counts)
        chunk_manifest = release_dir / "chunk_manifest.csv"
        if chunk_manifest.is_file():
            with chunk_manifest.open(encoding="utf-8", newline="") as handle:
                for row in csv.DictReader(handle):
                    corpus.sections.setdefault((row["document_id"], int(row["page"])), set()).add(row["section"])
        return corpus


CITATION = re.compile(r"(\S+)\s+(?:p\.?\s*)?(\d+)\s*(.*)", re.I)


def parse_citation(line: str, corpus: Corpus, problems: list[str], notices: list[str], label: str) -> dict | None:
    """一行引用 → {document_id, page, section}；格式或頁碼不對就記在 problems，章節對不上只提醒。"""
    found = CITATION.fullmatch(line.strip())
    if not found:
        problems.append(f"{label}：引用「{line}」看不懂，格式是「文件 頁碼 章節」，例如 RELIATEL 64 Economizer ...")
        return None
    name, page, section = found.group(1), int(found.group(2)), found.group(3).strip() or None
    document_id = ALIASES.get(name.upper(), name)
    if document_id not in corpus.page_counts:
        problems.append(f"{label}：不認得文件「{name}」，請寫 RELIATEL、PRECEDENT、LBNL 或完整的 document_id")
        return None
    if not 1 <= page <= corpus.page_counts[document_id]:
        problems.append(f"{label}：{_alias_of(document_id)} 只有 {corpus.page_counts[document_id]} 頁，沒有第 {page} 頁")
        return None
    if corpus.sections:
        on_page = corpus.sections.get((document_id, page), set())
        if not on_page:
            notices.append(f"{label}：{_alias_of(document_id)} 第 {page} 頁沒有切出段落（目錄、封面或只有圖），系統查不到這頁")
        elif section and section.lower() not in {name.lower() for name in on_page}:
            notices.append(f"{label}：{_alias_of(document_id)} 第 {page} 頁的章節是 {sorted(on_page)}，"
                           f"跟你寫的「{section}」不一樣（頁碼對就好，章節只是方便看）")
    return {"document_id": document_id, "page": page, "section": section}


def apply_sheet_row(plan_row: dict, sheet_row: dict, corpus: Corpus) -> tuple[dict, list[str], list[str]]:
    """把題目表的一列套到 question_plan 的一題上，回傳 (新的一題, 錯誤, 提醒)。"""
    label = plan_row["question_id"]
    problems: list[str] = []
    notices: list[str] = []
    question_type = plan_row["question_type"]
    for column, expected in (("題型", question_type), ("split", plan_row["split"]),
                             ("預期狀態", plan_row["expected_status"])):
        value = (sheet_row.get(column) or "").strip()
        if value and not value.startswith(expected):
            problems.append(f"{label}：「{column}」不能改（原本是 {expected}，表格裡是 {value}）")

    citations = [parse_citation(line, corpus, problems, notices, label) for line in _lines(sheet_row.get("引用"))]
    citations = [item for item in citations if item]
    question = (sheet_row.get("問題") or "").strip() or None
    confirmed = (sheet_row.get("已確認") or "").strip().lower() in CONFIRMED
    updated = {
        **plan_row,
        "question": question,
        "required_answer_points": _lines(sheet_row.get("答案要點")),
        "expected_pages_or_sections": citations,
        "expected_document_ids": list(dict.fromkeys(item["document_id"] for item in citations)),
        "expected_refusal_reason": (sheet_row.get("拒答原因") or "").strip() or None,
        "annotator": (sheet_row.get("出題者") or "").strip() or None,
        "reviewer": (sheet_row.get("核對者") or "").strip() or None,
        "notes": (sheet_row.get("備註") or "").strip() or None,
        "annotation_status": APPROVED if confirmed else PENDING,
    }

    if confirmed:
        missing = []
        if not question:
            missing.append("問題")
        if not updated["reviewer"]:
            missing.append("核對者")
        if question_type.startswith("answerable"):
            if not citations:
                missing.append("引用")
            if not updated["required_answer_points"]:
                missing.append("答案要點")
            # Precedent 整份只有 2 個 PDF 頁：同一頁不同小節也算兩段
            places = {(c["document_id"], c["page"], (c["section"] or "").lower()) for c in citations}
            if question_type == "answerable_cross_passage" and len(places) < 2:
                missing.append("至少兩個不同的引用（頁碼或章節不同；跨段落題）")
        elif not updated["expected_refusal_reason"]:
            missing.append("拒答原因")
        if missing:
            problems.append(f"{label}：標了已確認，但缺少 {'、'.join(missing)}")
    return updated, problems, notices


def read_sheet(path: Path) -> tuple[list[dict], str]:
    """讀題目表：先試 UTF-8（Excel 的「CSV UTF-8」），不行再試 Big5（Excel 預設另存的 CSV）。"""
    for encoding in ("utf-8-sig", "cp950"):
        try:
            with path.open(encoding=encoding, newline="") as handle:
                return list(csv.DictReader(handle)), encoding
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{path.name} 不是 UTF-8 也不是 Big5，請在 Excel 用「另存新檔 → CSV UTF-8」")


def selection_queries() -> set[str]:
    """組長選型用過的 M4 問題：選型規則規定不能再拿來調整系統，所以不能放進 50 題。"""
    if not SELECTION_INPUTS.is_file():
        return set()
    cases = json.loads(SELECTION_INPUTS.read_text(encoding="utf-8"))
    return {case["input"]["query"].strip() for case in cases if case.get("module") == "m4"}


def import_sheets(paths: list[Path], plan: Path, corpus: Corpus,
                  dry_run: bool = False) -> tuple[list[str], list[str], dict]:
    """把題目表轉回 question_plan。有任何錯誤就整個不寫入；dry_run 只檢查、不寫入。回傳 (錯誤, 提醒, 統計)。"""
    rows = read_jsonl(plan)
    by_id = {row["question_id"]: index for index, row in enumerate(rows)}
    problems: list[str] = []
    notices: list[str] = []
    seen: set[str] = set()
    for path in paths:
        sheet_rows, encoding = read_sheet(path)
        if encoding == "cp950":
            notices.append(f"{path.name} 是 Big5 編碼（Excel 預設的 CSV），已經照 Big5 讀進來")
        missing_columns = [column for column in ("題號", "問題", "引用", "已確認") if column not in (sheet_rows[0] if sheet_rows else {})]
        if missing_columns:
            problems.append(f"{path.name}：少了欄位 {missing_columns}，請用 export 轉出的表格來填")
            continue
        for sheet_row in sheet_rows:
            question_id = (sheet_row.get("題號") or "").strip()
            if question_id not in by_id:
                problems.append(f"{path.name}：不認得題號「{question_id}」")
                continue
            if question_id in seen:
                problems.append(f"{path.name}：題號 {question_id} 出現兩次")
                continue
            seen.add(question_id)
            updated, row_problems, row_notices = apply_sheet_row(rows[by_id[question_id]], sheet_row, corpus)
            rows[by_id[question_id]] = updated
            problems += row_problems
            notices += row_notices

    questions: dict[str, str] = {}
    banned = selection_queries()
    for row in rows:
        text = (row.get("question") or "").strip()
        if not text:
            continue
        if text in questions:
            problems.append(f"{row['question_id']}：跟 {questions[text]} 的問題一模一樣")
        questions[text] = row["question_id"]
        if text in banned:
            problems.append(f"{row['question_id']}：這是組長選型用過的題目，不能放進 50 題")

    stats = {split: {"filled": sum(bool(row.get("question")) for row in rows if row["split"] == split),
                     "approved": sum(row.get("annotation_status") == APPROVED for row in rows if row["split"] == split),
                     "total": sum(row["split"] == split for row in rows)} for split in SPLITS}
    if not problems and not dry_run:
        write_jsonl(plan, rows)
    return problems, notices, stats


# ---------- 指令 ----------

def main() -> int:
    parser = argparse.ArgumentParser(description="M4 評估題目表：轉出給 Excel 核對、核對完轉回 question_plan.jsonl")
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="轉出題目表（development、holdout 各一個檔案）")
    export.add_argument("--split", choices=(*SPLITS, "all"), default="all")
    back = commands.add_parser("import", help="把核對完的題目表轉回 question_plan.jsonl")
    back.add_argument("sheets", nargs="+", type=Path)
    back.add_argument("--dry-run", action="store_true", help="只檢查，不寫入 question_plan.jsonl")
    args = parser.parse_args()

    if args.command == "export":
        for split in SPLITS if args.split == "all" else (args.split,):
            try:
                count = export_sheet(QUESTION_PLAN, split, sheet_path(split))
                print(f"已轉出 {count} 題：{sheet_path(split)}")
            except FileExistsError as error:
                print(f"略過：{error}")
        return 0

    problems, notices, stats = import_sheets(args.sheets, QUESTION_PLAN, Corpus.load(), dry_run=args.dry_run)
    for notice in notices:
        print(f"提醒：{notice}")
    if problems:
        print("\n有問題，question_plan.jsonl 沒有改動：", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    if args.dry_run:
        print("檢查通過（--dry-run：沒有寫入 question_plan.jsonl）")
    for split in SPLITS:
        numbers = stats[split]
        print(f"{split}：{numbers['total']} 題，已填 {numbers['filled']} 題，已確認 {numbers['approved']} 題")
    print("同一個問題換句話問，要放在同一個 split（程式看不出來，請自己注意）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
