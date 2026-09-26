"""
檢查切好的段落（M4 第 2 步）

    python -m app.modules.knowledge.ingest.check_chunks            隨機抽 5 段檢查，並印出來給人看
    python -m app.modules.knowledge.ingest.check_chunks --all      全部段落都檢查（不印內容）
    python -m app.modules.knowledge.ingest.check_chunks --seed 7   用固定的亂數種子抽（重跑會抽到同樣的段落）

每一段檢查：
1. 英文單字之間有空格：不能有 25 個字母以上連在一起的字（pypdf 讀 ReliaTel 會變成 Thispublicationcovers…）。
2. 頁碼對得上：重新從 PDF 的那一頁（Precedent 是那一格）擷取文字，段落的每一行都要依序出現在裡面。
3. chunk_id 跟頁碼一致、原文的雜湊跟記錄的一樣。
最後列出組長選型時用過的手冊頁面，這些頁面有沒有切出段落、章節叫什麼（只列出來，不算失敗）。
"""

import argparse
import json
import random
import re
import sys
from pathlib import Path

from app.modules.knowledge.ingest import poppler
from app.modules.knowledge.ingest.build_chunks import (DEFAULT_OUTPUT, DEFAULT_SOURCE_DIR, RELEASE_DIR,
                                                       approved_documents)
from app.modules.knowledge.ingest.extract import normalize

ROOT = Path(__file__).resolve().parents[4]
SELECTION_INPUTS = ROOT / "evaluation" / "llm_bakeoff" / "selection" / "inputs.json"
GLUED = re.compile(r"[A-Za-z]{25,}")
SAMPLE_SIZE = 5


def glued_words(text: str) -> list[str]:
    """25 個字母以上連在一起的字（網址不算）。"""
    words = [word for word in text.split() if "/" not in word and "." not in word.strip(".")]
    return [found for word in words for found in GLUED.findall(word)]


def lines_in_order(text: str, page_text: str) -> str | None:
    """段落的每一行都依序出現在那一頁的文字裡：是的話回 None，否則回第一個找不到的行。"""
    haystack = normalize(page_text)
    position = 0
    for line in text.splitlines():
        needle = normalize(line)
        found = haystack.find(needle, position)
        if found < 0:
            return line
        position = found + len(needle)
    return None


def page_text(pdftotext: str, pdf: Path, chunk: dict) -> str:
    """照段落記的擷取方式（raw，或 panel x,y,寬,高），重新擷取那一頁。"""
    if chunk["locator"] == "raw":
        return poppler.raw_page(pdftotext, pdf, chunk["page"])
    box = tuple(int(value) for value in chunk["locator"].removeprefix("panel ").split(","))
    return poppler.cropped_page(pdftotext, pdf, chunk["page"], box)


def check_chunk(chunk: dict, text_of_page: str) -> list[str]:
    """一段的問題清單；空的代表通過。"""
    import hashlib

    problems = []
    if glued := glued_words(chunk["text"]):
        problems.append(f"字黏在一起：{glued[:3]}")
    if (missing := lines_in_order(chunk["text"], text_of_page)) is not None:
        problems.append(f"第 {chunk['page']} 頁找不到這一行：{missing[:60]!r}")
    if not chunk["chunk_id"].startswith(f"{chunk['document_id']}-p{chunk['page']:03d}-c"):
        problems.append("chunk_id 跟頁碼不一致")
    if hashlib.sha256(chunk["text"].encode("utf-8")).hexdigest() != chunk["sha256"]:
        problems.append("原文的雜湊跟記錄的不一樣")
    return problems


def selection_pages() -> list[tuple[str, int, str]]:
    """組長選型時用過的手冊頁面：(document_id, 頁碼, 選型時標的章節)。"""
    if not SELECTION_INPUTS.is_file():
        return []
    cases = json.loads(SELECTION_INPUTS.read_text(encoding="utf-8"))
    pages = []
    for case in cases:
        if case.get("module") != "m4":
            continue
        for item in case["input"]["evidence_pack"]:
            if item.get("page") is not None and (item["document_id"], item["page"], item["section"]) not in pages:
                pages.append((item["document_id"], item["page"], item["section"]))
    return pages


def main() -> int:
    parser = argparse.ArgumentParser(description="檢查 M4 切好的段落")
    parser.add_argument("--chunks", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE_DIR)
    parser.add_argument("--all", action="store_true", help="全部段落都檢查")
    parser.add_argument("--seed", type=int, help="亂數種子（不填就隨機，會印出來）")
    args = parser.parse_args()

    if not args.chunks.is_file():
        print(f"找不到 {args.chunks}：請先執行 python -m app.modules.knowledge.ingest.build_chunks", file=sys.stderr)
        return 1
    try:
        pdftotext = poppler.find_pdftotext()
    except poppler.PopplerError as error:
        print(f"沒有完成：{error}", file=sys.stderr)
        return 1
    with args.chunks.open("r", encoding="utf-8") as handle:
        chunks = [json.loads(line) for line in handle if line.strip()]
    pdfs = {row["document_id"]: args.source_dir / row["local_filename"]
            for row in approved_documents(RELEASE_DIR / "document_manifest.csv")}

    seed = args.seed if args.seed is not None else random.randrange(10_000)
    picked = chunks if args.all else random.Random(seed).sample(chunks, min(SAMPLE_SIZE, len(chunks)))
    cache: dict[tuple, str] = {}
    failures = 0
    for chunk in picked:
        key = (chunk["document_id"], chunk["page"], chunk["locator"])
        if key not in cache:
            cache[key] = page_text(pdftotext, pdfs[chunk["document_id"]], chunk)
        problems = check_chunk(chunk, cache[key])
        failures += bool(problems)
        if args.all and not problems:
            continue
        print(f"{'✗' if problems else '✓'} {chunk['chunk_id']}（PDF 第 {chunk['page']} 頁，"
              f"手冊印第 {chunk['printed_page'] or '—'} 頁）章節：{chunk['section'] or '—'}")
        for problem in problems:
            print(f"    問題：{problem}")
        if not args.all:
            print("    " + chunk["text"][:300].replace("\n", "\n    ") + ("…" if len(chunk["text"]) > 300 else ""))
            print()

    print(f"檢查了 {len(picked)} 段，{failures} 段有問題" + ("" if args.all else f"（亂數種子 {seed}）"))
    print("\n組長選型用過的頁面：")
    for document_id, page, section in selection_pages():
        ours = sorted({chunk["section"] or "—" for chunk in chunks
                       if chunk["document_id"] == document_id and chunk["page"] == page})
        print(f"  {'✓' if ours else '✗'} {document_id} 第 {page} 頁｜選型標的：{section}｜我們的章節：{'；'.join(ours) or '沒有段落'}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
