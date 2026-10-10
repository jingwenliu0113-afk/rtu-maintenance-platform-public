"""
測試用的合成手冊：自己寫的英文段落，不是真的手冊內容（真的手冊不能上 GitHub，自動檢查上也沒有）。

write_corpus(tmp_path) 會在暫存資料夾寫好建索引要的三個檔案（embedding=True 時 rag_manifest 記 embedding 模型，
建出 rtu-kb-v2 的索引，AI 版的測試用）：
段落檔 chunks.jsonl、文件清冊 document_manifest.csv、rag_manifest.yaml，而且彼此的雜湊對得上。
"""

import csv
import hashlib
import json
from pathlib import Path

import yaml

from app.modules.knowledge import models
from app.modules.knowledge.index import chunk_set_sha256, index_version_for

GUIDE = "TEST-RTU-GUIDE"
DATASET = "TEST-DATASET-NOTE"
DOCUMENTS = {
    GUIDE: {"title": "Synthetic RTU Service Guide (test only)", "document_version": "2026-01", "sha256": "a" * 64},
    DATASET: {"title": "Synthetic Dataset Note (test only)", "document_version": "2026-02", "sha256": "b" * 64},
}

# (document_id, page, section, text)
PASSAGES = [
    (GUIDE, 10, "Outdoor Air Damper Fault Detection",
     "Outdoor Air Damper Fault Detection\nThe controller compares the commanded outdoor air damper position with "
     "the damper feedback position. A stuck damper is reported as a fault."),
    (GUIDE, 11, "Compressor Protection",
     "Compressor Protection\nThe compressor stops when the high pressure cutout opens. After four trips the unit "
     "is locked out and needs a manual reset."),
    (GUIDE, 12, "Air Filters",
     "Air Filters\nInspect the air filters every month and replace dirty filters to keep the airflow."),
    (GUIDE, 13, "Compressor Module",
     "Compressor Module\nThe compressor module controls compressor staging and reports compressor status "
     "to the compressor board."),
    (DATASET, 3, "Simulated Faults",
     "Simulated Faults\nThe simulated data set includes condenser fouling with a fault intensity of ten percent."),
]


def chunk(document_id: str, page: int, section: str, text: str, ordinal: int = 1) -> dict:
    return {
        "chunk_id": f"{document_id}-p{page:03d}-c{ordinal:02d}", "document_id": document_id, "page": page,
        "printed_page": page, "ordinal": ordinal, "section": section, "heading_path": [section], "chapter": None,
        "locator": "raw", "text": text, "char_count": len(text),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }


def write_corpus(folder: Path, passages: list[tuple] = PASSAGES, approved: bool = True,
                 chunked_from: dict[str, str] | None = None, embedding: bool = False) -> tuple[Path, Path]:
    """寫好建索引要的三個檔案，回傳 (段落檔, 放清冊的資料夾)。chunked_from 可以故意寫錯切段落時的 PDF 雜湊。"""
    folder.mkdir(parents=True, exist_ok=True)
    chunks = [chunk(*passage) for passage in passages]
    chunks_path = folder / "chunks.jsonl"
    chunks_path.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in chunks), encoding="utf-8")

    used = list(dict.fromkeys(item["document_id"] for item in chunks))
    with (folder / "document_manifest.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["document_id", "title", "document_version", "download_url",
                                                    "sha256", "license_review", "downloaded_at", "local_filename",
                                                    "index_approved"],
                                lineterminator="\n")
        writer.writeheader()
        for document_id in used:
            writer.writerow({"document_id": document_id, **DOCUMENTS[document_id], "download_url": "",
                             "license_review": "test only", "downloaded_at": "2026-09-30",
                             "local_filename": f"{document_id}.pdf",
                             "index_approved": "true" if approved else "false"})

    chunk_set = chunk_set_sha256(chunks)
    shas = chunked_from or {document_id: DOCUMENTS[document_id]["sha256"] for document_id in used}
    rag_manifest = {"chunk_set_sha256": chunk_set, "chunking": {"chunker": "chunker-test"},
                    "documents": [{"document_id": document_id, "sha256": shas[document_id]} for document_id in used],
                    "embedding": {**models.EMBEDDING.manifest(), "dim": models.EMBEDDING_DIM} if embedding else None,
                    "index_version": index_version_for(chunk_set, models.EMBEDDING.manifest() if embedding else None)}
    (folder / "rag_manifest.yaml").write_text(yaml.safe_dump(rag_manifest, allow_unicode=True), encoding="utf-8")
    return chunks_path, folder
