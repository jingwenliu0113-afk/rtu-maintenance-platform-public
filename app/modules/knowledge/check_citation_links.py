"""
核對評估結果裡「畫面顯示的引用」頁碼和連結對不對（M4 第 8 步；REPORT 的 page_link_errors）

    python -m app.modules.knowledge.check_citation_links <評估結果檔.json> [--write 核對表.md]

只核對真的顯示在畫面上的句子引用的段落（review 欄 shown=true 的句子），每一筆看三件事：
1. 連結：引用的連結（段落 ID＋回答建立時的索引版本）開得到那一段，而且文件、PDF 頁碼跟引用寫的一樣
   （用的是頁面和 API 開原文時同一個 store.read_chunk）。
2. 頁碼：用 poppler 抽那一頁 PDF 的文字，段落的字有九成以上在那一頁，而且比前後一頁都吻合
   （#page=N 開到的那一頁真的就是引用的那段，不是差一頁）。
3. PDF：這台電腦有那份 PDF、SHA-256 跟清冊一樣（頁面才會提供「開 PDF 第 N 頁」）。
三件都對才算正確；錯誤件數就是 REPORT 指標表的 page_link_errors。

要在有 PDF、poppler、資料庫（建好同一個索引版本）的電腦上跑；不需要模型。
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from app.common import db
from app.modules.knowledge import pages, store
from app.modules.knowledge.ingest import poppler

MATCH_MIN = 0.9
_WORD = re.compile(r"[a-z0-9]{3,}")


def words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


def overlap(chunk_text: str, page_text: str) -> float:
    """段落的字（3 個字母以上）有幾成出現在那一頁。"""
    wanted = words(chunk_text)
    return len(wanted & words(page_text)) / len(wanted) if wanted else 0.0


def page_text(pdftotext: str, pdf: Path, page: int) -> str:
    if page < 1:
        return ""
    result = subprocess.run([pdftotext, "-f", str(page), "-l", str(page), "-layout", str(pdf), "-"],
                            capture_output=True, check=False)
    return result.stdout.decode("utf-8", errors="replace")


def displayed_citations(run: dict[str, Any]) -> list[dict[str, Any]]:
    """畫面顯示的句子引用的段落（同一題同一個引用編號只算一次）。"""
    found, seen = [], set()
    for item in run["results"]:
        for sentence in (item.get("review") or {}).get("answer_sentences", []):
            if not sentence.get("shown"):
                continue
            for passage in sentence["cited_passages"]:
                key = (item["question_id"], passage["citation_id"])
                if key not in seen:
                    seen.add(key)
                    found.append({"question_id": item["question_id"], **passage})
    return found


def check(run: dict[str, Any]) -> list[dict[str, Any]]:
    pdftotext = poppler.find_pdftotext()
    version = run["index_version"]
    rows = []
    with db.connect() as conn:
        for citation in displayed_citations(run):
            row = {**citation, "problems": []}
            chunk = store.read_chunk(conn, citation["document_id"], citation["chunk_id"], version)
            if chunk is None:
                row["problems"].append("連結開不到這段（這個索引版本沒有）")
                rows.append(row)
                continue
            if (chunk["document_id"], chunk["page"]) != (citation["document_id"], citation["page"]):
                row["problems"].append(f"連結開到第 {chunk['page']} 頁，引用寫第 {citation['page']} 頁")
            pdf = pages._pdf_path(citation["document_id"])
            if pdf is None:
                row["problems"].append("這台電腦沒有這份 PDF，或 SHA-256 跟清冊不一樣")
                rows.append(row)
                continue
            scores = {page: overlap(chunk["text"], page_text(pdftotext, pdf, page))
                      for page in (citation["page"] - 1, citation["page"], citation["page"] + 1)}
            row["overlap"] = round(scores[citation["page"]], 3)
            if scores[citation["page"]] < MATCH_MIN:
                row["problems"].append(f"PDF 第 {citation['page']} 頁只找到段落的 {scores[citation['page']]:.0%}")
            elif max(scores, key=scores.get) != citation["page"]:
                row["problems"].append(f"段落跟第 {max(scores, key=scores.get)} 頁更吻合")
            rows.append(row)
    return rows


def to_markdown(run: dict[str, Any], rows: list[dict[str, Any]], source: str) -> str:
    errors = sum(bool(row["problems"]) for row in rows)
    lines = [f"# M4 引用頁碼／連結核對：{source}", "",
             f"索引 `{run['index_version']}`、split {run['split']}；"
             f"核對畫面顯示的句子引用的段落，共 {len(rows)} 筆（同一題同一個引用編號算一筆）。",
             "方法：`python -m app.modules.knowledge.check_citation_links`（連結開得到、頁碼一致、PDF 那一頁有這段且比前後頁吻合、"
             "PDF 雜湊對）。", "",
             f"**錯誤 {errors} 件**（page_link_errors={errors}）", "",
             "| 題 | 引用 | 段落 | PDF 頁 | 那一頁吻合 | 結果 |", "|---|---|---|---|---|---|"]
    for row in rows:
        result = "✓" if not row["problems"] else "✗ " + "；".join(row["problems"])
        lines.append(f"| {row['question_id']} | {row['citation_id']} | `{row['chunk_id']}` | {row['page']} | "
                     f"{row.get('overlap', '—')} | {result} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="核對評估結果裡畫面顯示的引用頁碼和連結")
    parser.add_argument("run", type=Path, help="評估結果檔（evaluate --method rag 的 json）")
    parser.add_argument("--write", type=Path, help="核對表寫到這個 Markdown 檔")
    args = parser.parse_args()
    run = json.loads(args.run.read_text(encoding="utf-8"))
    try:
        rows = check(run)
    except (poppler.PopplerError, RuntimeError) as error:
        print(f"沒有完成：{error}", file=sys.stderr)
        return 1
    markdown = to_markdown(run, rows, args.run.name)
    if args.write:
        args.write.write_text(markdown, encoding="utf-8", newline="\n")
        print(f"已寫到 {args.write}")
    errors = sum(bool(row["problems"]) for row in rows)
    print(f"核對 {len(rows)} 筆，錯誤 {errors} 件")
    for row in rows:
        if row["problems"]:
            print(f"  {row['question_id']} {row['citation_id']} {row['chunk_id']}：{'；'.join(row['problems'])}")
    return 0 if errors == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
