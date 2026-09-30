"""
把三份手冊切成段落（M4 第 2 步；docs/04 第 5 節）

先執行 data_factory 的 ingest_m4 下載手冊、建好 document_manifest.csv，再執行（在 rtu-maintenance-platform 資料夾裡）：

    python -m app.modules.knowledge.ingest.build_chunks

會做的事：
1. 只處理清冊裡 role=primary、approved_for_poc=true 的文件；PDF 的 SHA-256 要跟清冊一樣，不一樣就停下來。
2. 用 poppler 擷取文字、切段落（規則見 extract.py、chunker.py）。
3. 輸出三個檔案：
   - data_factory/work/m4_chunks/chunks.jsonl：每段的完整資料，含手冊原文。原文等於手冊內容，跟 PDF 一樣不上 GitHub。
   - data_factory/releases/draft-v001/m4/chunk_manifest.csv：每段的 ID、頁碼、章節、字數、雜湊（沒有原文），上 GitHub。
     在 Mac 重建後比對這份，就知道兩台電腦切出來的段落是不是一模一樣。
   - data_factory/releases/draft-v001/m4/rag_manifest.yaml：切法的參數、poppler 版本、每份文件的雜湊（docs/04 第 5 節）。
     index_version 由整組段落的雜湊決定（見 app/modules/knowledge/index.py）；embedding、reranker 第 6 步再補。
"""

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

import yaml

from app.modules.knowledge.index import index_version_for
from app.modules.knowledge.ingest import chunker, poppler
from app.modules.knowledge.ingest.extract import LAYOUTS, extract_document

ROOT = Path(__file__).resolve().parents[4]
RELEASE_DIR = ROOT / "data_factory" / "releases" / "draft-v001" / "m4"
DEFAULT_SOURCE_DIR = ROOT / "data_factory" / "work" / "m4_sources"
DEFAULT_OUTPUT = ROOT / "data_factory" / "work" / "m4_chunks" / "chunks.jsonl"

MANIFEST_FIELDS = ("chunk_id", "document_id", "page", "printed_page", "ordinal", "section", "char_count", "sha256")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def approved_documents(manifest_csv: Path) -> list[dict[str, str]]:
    """清冊裡要切的文件：主要文件、核准用於 PoC、而且有版面規則。"""
    with manifest_csv.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    return [row for row in rows
            if row["role"] == "primary" and row["approved_for_poc"] == "true" and row["document_id"] in LAYOUTS]


def check_source(row: dict[str, str], source_dir: Path) -> Path:
    """PDF 要在、而且 SHA-256 跟清冊一樣；否則丟 ValueError（訊息寫怎麼修）。"""
    pdf = source_dir / row["local_filename"]
    if not pdf.is_file():
        raise ValueError(f"找不到 {pdf.name}：請先執行 python -m data_factory.pipelines.ingest_m4 --download ...")
    if not row["sha256"]:
        raise ValueError(f"清冊裡 {row['document_id']} 沒有 sha256：請先執行 ingest_m4 建立清冊")
    if sha256_file(pdf) != row["sha256"]:
        raise ValueError(f"{pdf.name} 的 SHA-256 跟清冊不一樣：檔案換過了，請重新執行 ingest_m4 並重新確認授權")
    return pdf


def chunk_set_sha256(chunks: list[chunker.Chunk]) -> str:
    """整組段落的雜湊：ID 或內容改了任何一段，這個值就不一樣。"""
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(f"{chunk.chunk_id} {chunk.sha256}\n".encode("utf-8"))
    return digest.hexdigest()


def build(source_dir: Path, manifest_csv: Path, output: Path, release_dir: Path) -> dict:
    pdftotext = poppler.find_pdftotext()
    poppler_version = poppler.check_is_poppler(poppler.version_text(pdftotext), pdftotext)
    all_chunks: list[chunker.Chunk] = []
    documents = []
    for row in approved_documents(manifest_csv):
        pdf = check_source(row, source_dir)
        units = extract_document(pdf, row["document_id"], pdftotext)
        chunks = chunker.chunk_document(row["document_id"], units)
        all_chunks += chunks
        documents.append({"document_id": row["document_id"], "sha256": row["sha256"],
                          "pages": max(unit.page for unit in units), "chunks": len(chunks)})

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="\n") as handle:
        for chunk in all_chunks:
            handle.write(json.dumps(chunk.to_dict(), ensure_ascii=False) + "\n")

    with (release_dir / "chunk_manifest.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=MANIFEST_FIELDS, lineterminator="\n")
        writer.writeheader()
        for chunk in all_chunks:
            writer.writerow({field: getattr(chunk, field) for field in MANIFEST_FIELDS})

    rag_manifest = {
        "chunk_set_sha256": chunk_set_sha256(all_chunks),
        "extractor": {"tool": "poppler pdftotext", "version": poppler_version,
                      "modes": "ReliaTel、LBNL 用 -raw 加 -bbox-layout 的字高判斷標題；Precedent 照格子裁切用 -layout"},
        "chunking": {"chunker": chunker.CHUNKER_VERSION, "max_chars": chunker.MAX_CHARS,
                     "overlap_chars": chunker.OVERLAP_CHARS, "min_chars": chunker.MIN_CHARS,
                     "min_words": chunker.MIN_WORDS, "rule": "不跨頁（Precedent 不跨格）；碰到標題換段；小節太長時在行與行之間切開"},
        "page_numbering": "page 是 PDF 實際頁碼；printed_page 是手冊上印的頁碼",
        "documents": documents,
        "embedding": None,       # 第 6 步補
        "reranker": None,        # 第 6 步補
        "index_version": index_version_for(chunk_set_sha256(all_chunks)),
    }
    with (release_dir / "rag_manifest.yaml").open("w", encoding="utf-8", newline="\n") as handle:
        yaml.safe_dump(rag_manifest, handle, allow_unicode=True, sort_keys=False)
    return rag_manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="把 M4 的手冊切成段落")
    parser.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE_DIR, help="下載的 PDF 放在哪裡")
    parser.add_argument("--manifest", type=Path, default=RELEASE_DIR / "document_manifest.csv", help="文件清冊")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="段落（含原文）要寫到哪裡")
    args = parser.parse_args()
    try:
        result = build(args.source_dir, args.manifest, args.output, RELEASE_DIR)
    except (poppler.PopplerError, ValueError) as error:
        print(f"沒有完成：{error}", file=sys.stderr)
        return 1
    for document in result["documents"]:
        print(f"{document['document_id']}：{document['pages']} 頁，切成 {document['chunks']} 段")
    print(f"段落（含原文）：{args.output}")
    print(f"段落清單與切法：{RELEASE_DIR / 'chunk_manifest.csv'}、{RELEASE_DIR / 'rag_manifest.yaml'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
